# SPDX-License-Identifier: AGPL-3.0-or-later

"""Runs, ingest, metrics, media, annotations, shares and logs."""
from __future__ import annotations
import asyncio
import json
import time
from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...sources import source_for
from .. import table_views
from ..uploads import body_to_blob
from ...store import audit as audit_store, blobs, health as health_store, logs as logs_store, media, metrics, runs as runs_store, sweeps as sweeps_store, users as users_store
from ...store.db import row as as_row, rows as as_rows, select_rows, session_factory
from ...store.models import Annotation, Run, RunTable
from .schemas import HeartbeatIn, IngestIn, LogIngestIn, MetricsIn, ProgressIn, RunIn, SessionBeatIn, ShareIn
from .access import _project, _run, _token_principal, db, principal

MEDIA_MAX_BYTES = 25 * 1024 * 1024
router = APIRouter()

# ------------------------------------------------------------------- runs
@router.get("/projects/{pid}/runs")
async def project_runs(pid: str, who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"runs": await runs_store.list_runs(conn, pid)}


@router.post("/projects/{pid}/runs", status_code=201)
async def upsert_run(pid: str, body: RunIn,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    # A kernel's ingest token registers its own run on start-up; ingesting
    # metrics already creates the row, so refusing here would only lose the
    # config the client sends along with it.
    await _project(conn, who, pid, "write" if who.may("write") else "ingest")
    fields = {"name": body.name or body.key, "state": body.state}
    if body.config is not None:
        fields["config"] = body.config
    if body.tags is not None:
        fields["tags"] = body.tags
    run_id = await runs_store.upsert(conn, pid, body.key, **fields)
    await conn.commit()
    return {"id": run_id, "key": body.key}


@router.post("/projects/{pid}/ingest/metrics", status_code=204)
async def ingest_metrics(pid: str, body: IngestIn,
                         who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    """Write points by run key, for kernels that only know the project token."""
    await _project(conn, who, pid, "ingest")
    run_id = await runs_store.upsert(conn, pid, body.run,
                                     name=body.run.upper())
    now = time.time()
    counts = await metrics.counts_for(
        conn, run_id, [(p.key, p.step) for p in body.points])
    points = []
    for p in body.points:
        attempt = p.attempt
        if attempt is None:
            attempt = counts.get((p.key, p.step), 0)
            counts[(p.key, p.step)] = attempt + 1
        points.append((p.key, p.step, attempt, p.value, p.wall or now))
    await metrics.log_points(conn, run_id, points,
                             ids=[p.id for p in body.points])
    await runs_store.touch(conn, run_id)
    await conn.commit()


async def _run_action(conn, run_id: str) -> str:
    run = await runs_store.get(conn, run_id) or {}
    state = str(run.get("state") or "").lower()
    summary = run.get("summary") or {}
    if state in ("canceled", "stopped") or summary.get("stop_requested"):
        return "stop"
    return "continue"


@router.post("/projects/{pid}/ingest/heartbeat")
async def ingest_heartbeat(pid: str, body: HeartbeatIn, request: Request,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "ingest")
    fields = {"name": body.run.upper()}
    if body.state:
        fields["state"] = body.state
    run_id = await runs_store.upsert(conn, pid, body.run, **fields)
    await runs_store.update_summary(conn, run_id, body.data)
    await runs_store.touch(conn, run_id)
    await sweeps_store.maybe_prune_run(conn, run_id)
    action = await _run_action(conn, run_id)
    await conn.commit()
    return {"ok": True, "action": action}


@router.post("/projects/{pid}/ingest/progress")
async def ingest_progress(pid: str, body: ProgressIn,
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "ingest")
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "progress name is required")
    run_id = await runs_store.upsert(conn, pid, body.run,
                                     name=body.run.upper())
    item = {
        "name": name,
        "label": body.label.strip() or name,
        "current": float(body.current),
        "total": float(body.total) if body.total is not None else None,
        "unit": body.unit.strip(),
        "status": body.status.strip() or "running",
        "detail": body.detail.strip(),
        "updated_at": float(body.ts or time.time()),
    }
    await runs_store.update_summary(conn, run_id, {"progress": {name: item}})
    await runs_store.touch(conn, run_id)
    action = await _run_action(conn, run_id)
    await conn.commit()
    return {"ok": True, "action": action, "progress": item}


@router.get("/runs/{run_id}/progress")
async def get_run_progress(run_id: str, who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    run = await _run(conn, who, run_id)
    summary = run.get("summary") or {}
    return {
        "run_id": run_id,
        "key": run["key"],
        "state": run["state"],
        "phase": summary.get("phase") or "",
        "progress": summary.get("progress") or {},
    }


@router.get("/projects/{pid}/runs/{run_key}/progress")
async def get_project_run_progress(pid: str, run_key: str,
                                   who: rbac.Principal = Depends(principal),
                                   conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    run = await runs_store.by_key(conn, pid, run_key)
    if run is None:
        raise HTTPException(404, "run not found")
    summary = run.get("summary") or {}
    return {
        "run_id": run["id"],
        "key": run["key"],
        "state": run["state"],
        "phase": summary.get("phase") or "",
        "progress": summary.get("progress") or {},
    }


@router.post("/projects/{pid}/ingest/logs")
async def ingest_logs(pid: str, body: LogIngestIn, request: Request,
                      who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "ingest")
    run_id = await runs_store.upsert(conn, pid, body.run,
                                     name=body.run.upper())
    payload = [item.model_dump() for item in body.lines]
    count = await asyncio.to_thread(
        logs_store.append, request.app.state.db_path, run_id, payload)
    await runs_store.touch(conn, run_id)
    action = await _run_action(conn, run_id)
    await conn.commit()
    return {"ingested": count, "action": action}


@router.post("/projects/{pid}/ingest/session")
async def ingest_session(pid: str, body: SessionBeatIn, request: Request,
                         conn: AsyncSession = Depends(db)):
    """Progress from a session that is still running.

    A remote kernel cannot be read until its output is collected, so the training
    loop posts its own heartbeat. The generic payload is target, step and a
    metrics map; the older SPICE payload (tag, ep, named fields) is mapped
    onto the same run. The live sample is replaced by the full row at the
    same step when the session ends.
    """
    plaintext = request.headers.get("X-Auth-Token", "")
    if not plaintext:
        header = request.headers.get("Authorization", "")
        if header.lower().startswith("bearer "):
            plaintext = header[7:].strip()
    if not plaintext:
        raise HTTPException(401, "bad token")
    who = await _token_principal(conn, plaintext)
    await _project(conn, who, pid, "ingest")

    key = (body.target or body.tag).strip()
    if not key:
        raise HTTPException(422, "target is required")
    step = body.step or body.ep
    run_id = await runs_store.upsert(conn, pid, key,
                                     name=key.upper(), state="running",
                                     adapter="kaggle")
    now = time.time()
    values = list(body.metrics.items())
    values += [("b_q_mean", body.q_mean), ("site_q_mean", body.q_site_mean),
               ("fit_best", body.fit_best), ("fit_mean", body.fit_mean),
               ("n_survivors", body.n_survivors),
               ("b_steps_mean", body.steps_mean)]
    env = {}
    if body.env and len(body.env) == 3:
        env = {"ph": body.env[0], "temp": body.env[1],
               "ionic": body.env[2]}
        values += [("env_ph", body.env[0]), ("env_temp", body.env[1]),
                   ("env_ionic", body.env[2])]
    points = [(name, float(step), 0, float(value), body.ts or now)
              for name, value in values if value is not None]
    await metrics.log_points(conn, run_id, points)

    run = await runs_store.get(conn, run_id) or {}
    summary = run.get("summary") or {}
    done = max(int(summary.get("steps") or summary.get("episodes") or 0),
               step + 1)
    patch = {"status": "running", "steps": done, "episodes": done}
    for name in ("last_q", "last_fit", "last_survivors"):
        source = {"last_q": body.q_mean, "last_fit": body.fit_best,
                  "last_survivors": body.n_survivors}[name]
        if source is not None:
            patch[name] = source
    budget = body.max_steps or body.max_episodes
    if budget:
        patch["max_steps"] = budget
        patch["max_episodes"] = budget
    if env:
        patch["last_env"] = env
    best = summary.get("best_q")
    if body.q_mean is not None and (best is None or body.q_mean > best):
        patch["best_q"] = body.q_mean
    await runs_store.update_summary(conn, run_id, patch)
    await runs_store.touch(conn, run_id)
    action = await _run_action(conn, run_id)
    await conn.commit()
    return {"ok": True, "action": action}


@router.post("/projects/{pid}/ingest/media", status_code=201)
async def ingest_media(pid: str, request: Request, run: str, key: str = "figure",
                       step: float = 0.0,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    """Upload one image or file as the raw request body.

    Raw bytes rather than multipart keep the client stdlib-only and the form
    parser out of the dependency list. The media type comes from the request
    header, so a caller that does not set one gets a download link instead of
    a broken `<img>`.
    """
    await _project(conn, who, pid, "ingest")
    sha, size = await body_to_blob(request, request.app.state.db_path,
                                   MEDIA_MAX_BYTES)
    mime = (request.headers.get("content-type") or "application/octet-stream")
    mime = mime.split(";")[0].strip().lower() or "application/octet-stream"
    run_id = await runs_store.upsert(conn, pid, run, name=run.upper())
    media_id = await media.log(conn, run_id, key, float(step), mime, sha, size)
    await runs_store.touch(conn, run_id)
    await conn.commit()
    return {"id": media_id, "key": key, "step": float(step), "sha256": sha,
            "size": size, "mime": mime}


@router.post("/runs/{run_id}/metrics", status_code=204)
async def run_metrics(run_id: str, body: MetricsIn,
                      who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    run = await _run(conn, who, run_id)
    if not await rbac.allows(conn, who, run["project_id"], "write"):
        raise HTTPException(404, "run not found")
    now = time.time()
    counts = await metrics.counts_for(
        conn, run_id, [(p.key, p.step) for p in body.points])
    points = []
    for p in body.points:
        attempt = p.attempt
        if attempt is None:
            attempt = counts.get((p.key, p.step), 0)
            counts[(p.key, p.step)] = attempt + 1
        points.append((p.key, p.step, attempt, p.value, p.wall or now))
    await metrics.log_points(conn, run_id, points,
                             ids=[p.id for p in body.points])
    await runs_store.touch(conn, run_id)
    await conn.commit()


@router.get("/runs/{run_id}")
async def get_run(run_id: str, who: rbac.Principal = Depends(principal),
                  conn: AsyncSession = Depends(db)):
    run = await _run(conn, who, run_id)
    group = (run.get("config") or {}).get("group")
    group_runs: list[dict] = []
    if group:
        peers = await runs_store.list_runs(conn, run["project_id"], limit=200)
        group_runs = [
            {"id": p["id"], "key": p["key"], "name": p["name"],
             "state": p["state"],
             "rank": (p.get("config") or {}).get("rank"),
             "world_size": (p.get("config") or {}).get("world_size")}
            for p in peers if (p.get("config") or {}).get("group") == group
        ]
    return {"run": run, "keys": await metrics.keys(conn, run_id),
            "group_runs": group_runs}


@router.post("/runs/{run_id}/reproduce")
async def reproduce_run(run_id: str, body: dict | None = None,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    """Build (and optionally launch) a reproducible job spec from a past run."""
    run = await _run(conn, who, run_id)
    cfg = dict(run.get("config") or {})
    prov = dict(cfg.pop("provenance", {}) or {})
    payload = dict(body or {})
    new_key = str(payload.get("run_key") or f"{run['key']}-repro")
    spec = {
        "run_key": new_key,
        "command": prov.get("command") or "",
        "git_commit": prov.get("git_commit") or "",
        "git_branch": prov.get("git_branch") or "",
        "git_patch": prov.get("git_patch") or "",
        "env": prov.get("env") or {},
        "lockfile": prov.get("lockfile") or {},
        "seed": cfg.get("seed"),
        "config": cfg,
    }
    return {"source_run_id": run_id, "source_run_key": run["key"],
            "reproduce": spec}


@router.get("/runs/{run_id}/metrics")
async def run_series(run_id: str, keys: str = "", max_points: int = 1500,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    await _run(conn, who, run_id)
    wanted = [k.strip() for k in keys.split(",") if k.strip()]
    if not wanted:
        wanted = (await metrics.keys(conn, run_id))[:metrics.MAX_KEYS]
    return {"run_id": run_id,
            "series": await metrics.series_map(
                conn, run_id, wanted,
                max(3, min(max_points, metrics.MAX_POINTS)))}


@router.get("/projects/{pid}/series")
async def project_series(pid: str, runs: str = "", keys: str = "",
                         max_points: int = 800,
                         who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    """Series for several runs at once, which is what the compare view reads.

    Runs are named by id. A run from another project is dropped rather than
    refused, so a shared link that loses access shows less, not an error.
    Without `runs`, the 20 most recently updated runs are used.
    """
    await _project(conn, who, pid)
    wanted_ids = [item.strip() for item in runs.split(",") if item.strip()]
    if wanted_ids:
        found = as_rows(await conn.execute(
            select_rows(Run).where(Run.project_id == pid,
                                   Run.id.in_(wanted_ids))))
        order = {run_id: index for index, run_id in enumerate(wanted_ids)}
        rows = sorted(found, key=lambda row: order.get(row["id"], len(order)))
    else:
        rows = as_rows(await conn.execute(
            select_rows(Run).where(Run.project_id == pid)
            .order_by(Run.updated_at.desc()).limit(20)))
    wanted_keys = [key.strip() for key in keys.split(",") if key.strip()]
    out = []
    for row in rows:
        run = await runs_store.get(conn, row["id"]) or {}
        available = wanted_keys or (await metrics.keys(conn, row["id"]))[:8]
        provenance = (run.get("config") or {}).get("provenance") or {}
        out.append({
            "id": row["id"], "key": row["key"], "name": row["name"],
            "color": row["color"], "state": row["state"],
            "tags": run.get("tags") or [],
            "summary": run.get("summary") or {},
            "git_commit": provenance.get("git_commit") or "",
            "git_dirty": bool(provenance.get("git_dirty")),
            "series": await metrics.series_map(
                conn, row["id"], available, max(50, min(max_points, 4000))),
        })
    return {"runs": out}


@router.get("/runs/{run_id}/tables")
async def run_tables(run_id: str, who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    """Which tables a run has, so a panel with no kind can pick the first."""
    await _run(conn, who, run_id)
    found = await conn.execute(
        select(RunTable.kind, RunTable.nrows, RunTable.updated_at)
        .where(RunTable.run_id == run_id).order_by(RunTable.kind))
    return {"tables": as_rows(found)}


@router.get("/runs/{run_id}/tables/{kind}")
async def run_table(run_id: str, kind: str,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    await _run(conn, who, run_id)
    row = as_row(await conn.execute(
        select(RunTable.header, RunTable.rows).where(RunTable.run_id == run_id,
                                                      RunTable.kind == kind)))
    if row is None:
        return {"header": [], "rows": []}
    header, rows = json.loads(row["header"]), json.loads(row["rows"])
    # A profile that publishes repeated rows can normalise its table.
    rows = table_views.apply(kind, header, rows)
    return {"header": header, "rows": rows}


@router.get("/runs/{run_id}/media")
async def run_media(run_id: str, key: str = "", limit: int = 50,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    await _run(conn, who, run_id)
    limit = max(1, min(200, limit))
    return {"media": await media.latest(conn, run_id, key or None, limit),
            "keys": await media.keys(conn, run_id)}


@router.get("/media/{media_id}")
async def get_media(media_id: str, request: Request,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    row = await media.get(conn, media_id)
    if row is None:
        raise HTTPException(404, "media not found")
    await _run(conn, who, row["run_id"])
    root = blobs.root_for(request.app.state.db_path)
    data = await asyncio.to_thread(blobs.read, root, row["sha256"])
    if data is None:
        raise HTTPException(404, "media bytes are missing")
    return Response(content=data, media_type=row["mime"], headers={
        "Cache-Control": "private, max-age=86400",
        "Content-Disposition": "inline"})


@router.get("/runs/{run_id}/annotations")
async def run_annotations(run_id: str, who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _run(conn, who, run_id)
    found = await conn.execute(select_rows(Annotation)
                               .where(Annotation.run_id == run_id)
                               .order_by(Annotation.created_at))
    return {"annotations": as_rows(found)}


async def _shareable_run(conn, who: rbac.Principal, run_id: str) -> dict:
    run = await _run(conn, who, run_id)
    if not await rbac.allows(conn, who, run["project_id"], "write"):
        raise HTTPException(404, "run not found")
    return run


@router.get("/runs/{run_id}/shares")
async def get_run_shares(run_id: str, who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    await _shareable_run(conn, who, run_id)
    return {"shares": await rbac.run_shares(conn, run_id)}


@router.post("/runs/{run_id}/shares", status_code=201)
async def add_run_share(run_id: str, body: ShareIn,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    run = await _shareable_run(conn, who, run_id)
    email = body.email.strip().lower()
    if not email:
        raise HTTPException(400, "an email address is required")
    target = await users_store.find_by_email(conn, email)
    if target is None:
        raise HTTPException(404, "user not found")
    if target["id"] == who.user_id:
        raise HTTPException(400, "you already have access")
    if target["is_admin"] or await rbac.project_role(
            conn, target["id"], run["project_id"]):
        raise HTTPException(400, "user already has access through the project")
    if await rbac.run_granted(conn, target["id"], run_id):
        raise HTTPException(400, "this run is already shared with that user")
    await rbac.share_run(conn, run_id, target["id"], who.user_id)
    await audit_store.write(conn, who.user_id, "run.share", run_id,
                            {"email": email})
    await conn.commit()
    return {"user_id": target["id"], "email": target["email"]}


@router.delete("/runs/{run_id}/shares/{user_id}", status_code=204)
async def remove_run_share(run_id: str, user_id: str,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    await _shareable_run(conn, who, run_id)
    await rbac.unshare_run(conn, run_id, user_id)
    await audit_store.write(conn, who.user_id, "run.unshare", run_id,
                            {"user_id": user_id})
    await conn.commit()


@router.post("/runs/{run_id}/heartbeat", status_code=204)
async def heartbeat(run_id: str, body: dict = Body(default_factory=dict),
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    run = await _run(conn, who, run_id)
    if not await rbac.allows(conn, who, run["project_id"], "write"):
        raise HTTPException(404, "run not found")
    await runs_store.update_summary(conn, run_id, body)
    await runs_store.touch(conn, run_id)
    await sweeps_store.maybe_prune_run(conn, run_id)
    await conn.commit()


@router.get("/runs/{run_id}/health")
async def run_health(run_id: str, open_only: bool = False,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    """Health findings for one run, newest first.

    Only the background scheduler writes these; reading is enough for the
    run page and for a script that wants to poll before opening the UI.
    """
    await _run(conn, who, run_id)
    return {"events": await health_store.for_run(conn, run_id, open_only)}


@router.post("/runs/{run_id}/stop")
async def stop_run(run_id: str, who: rbac.Principal = Depends(principal),
                   conn: AsyncSession = Depends(db)):
    run = await _run(conn, who, run_id)
    if not await rbac.allows(conn, who, run["project_id"], "write"):
        raise HTTPException(404, "run not found")
    await runs_store.update_summary(conn, run_id, {"stop_requested": True})
    await runs_store.touch(conn, run_id)
    await conn.commit()
    return {"ok": True, "action": "stop"}


@router.get("/runs/{run_id}/logs")
async def run_logs(run_id: str, request: Request, after_seq: int = 0,
                   limit: int = 500, stream: str = "", q: str = "",
                   who: rbac.Principal = Depends(principal),
                   conn: AsyncSession = Depends(db)):
    await _run(conn, who, run_id)
    return await asyncio.to_thread(
        logs_store.read, request.app.state.db_path, run_id,
        after_seq=after_seq, limit=limit, stream=stream, query=q)


@router.get("/runs/{run_id}/logs/stream")
async def stream_run_logs(run_id: str, request: Request, after_seq: int = 0,
                          stream: str = "", q: str = "",
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _run(conn, who, run_id)
    db_path = request.app.state.db_path

    async def events():
        cursor = int(after_seq)
        idle_ticks = 0
        while True:
            if await request.is_disconnected():
                break
            chunk = await asyncio.to_thread(
                logs_store.read, db_path, run_id,
                after_seq=cursor, limit=500, stream=stream, query=q)
            lines = chunk.get("lines") or []
            if lines:
                cursor = int(chunk.get("next_seq") or cursor)
                idle_ticks = 0
                payload = json.dumps({"lines": lines, "next_seq": cursor},
                                     ensure_ascii=False)
                yield f"data: {payload}\n\n"
            else:
                idle_ticks += 1
                if idle_ticks % 20 == 0:
                    yield ": keepalive\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(events(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    })


@router.get("/projects/{pid}/stream")
async def stream_project_runs(pid: str, request: Request,
                              who: rbac.Principal = Depends(principal),
                              conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    db_path = request.app.state.db_path
    factory = session_factory(db_path)

    async def events():
        last_sig = None
        idle_ticks = 0
        while True:
            if await request.is_disconnected():
                break
            async with factory() as s:
                rows = await runs_store.list_runs(s, pid, limit=100)
            sig = tuple((r["id"], r["state"], r["updated_at"]) for r in rows)
            if last_sig is not None and sig != last_sig:
                idle_ticks = 0
                payload = json.dumps({"runs": rows}, ensure_ascii=False)
                yield f"data: {payload}\n\n"
            else:
                idle_ticks += 1
                if idle_ticks % 10 == 0:
                    yield ": keepalive\n\n"
            last_sig = sig
            await asyncio.sleep(2.0)

    return StreamingResponse(events(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    })


@router.get("/projects/{pid}/logs")
async def project_logs(pid: str, name: str = "train", tag: str = "",
                       lines: int = 200,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid)
    source = source_for(pid, project["config"])
    if source is None:
        raise HTTPException(404, "project has no watched directory")
    return {"text": await asyncio.to_thread(source.log_tail, name, tag, lines)}
