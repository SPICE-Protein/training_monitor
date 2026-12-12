# SPDX-License-Identifier: AGPL-3.0-or-later

"""Placement, admission policy and executor jobs."""
from __future__ import annotations
import asyncio
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...exec import placement, policy as exec_policy, refill as exec_refill
from ...store import jobs as jobs_store, projects as projects_store, runs as runs_store
from ...store.db import rows as as_rows, select_rows
from ...store.models import Run, RunSession
from .schemas import ActionIn, JobIn, PlacementIn, PolicyIn, RefillPatchIn
from .access import _project, db, principal
from .jobs import start_job

router = APIRouter()

@router.get("/exec/adapters")
async def exec_adapters(who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    """Every execution adapter and the fields its config needs.

    Account metadata is included so an adapter's account field can be a
    select. It carries labels and provider usernames, never a credential.
    """
    from ...adapters import registry
    from ...compute import accounts as compute_accounts
    found = await compute_accounts.list_accounts(conn)
    return {"adapters": registry.schema(),
            "accounts": [{"id": row["id"], "provider": row["provider"],
                          "label": row["label"], "username": row["username"],
                          "is_default": bool(row["is_default"])}
                         for row in found]}


# ----------------------------------------------------------------- placement
@router.get("/projects/{pid}/placements")
async def project_placements(pid: str, hours: float = 0.0,
                             budget: float | None = None,
                             need: str = "",
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    """Every configured execution backend, ranked for one session."""
    project = await _project(conn, who, pid)
    wanted = {part.strip() for part in need.split(",") if part.strip()}
    rows = placement.ranked(project["config"], wanted, hours, budget)
    chosen = next((row for row in rows if row["eligible"]), None)
    return {"candidates": rows, "chosen": chosen}


@router.post("/projects/{pid}/placements/choose")
async def choose_placement(pid: str, body: PlacementIn,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid, "exec")
    chosen = placement.choose(project["config"], set(body.need), body.hours,
                              body.budget)
    if chosen is None:
        raise HTTPException(
            409, "no configured backend can take this session within its limits")
    return {"chosen": chosen,
            "candidates": placement.ranked(project["config"], set(body.need),
                                           body.hours, body.budget)}


@router.get("/projects/{pid}/policy")
async def project_policy(pid: str, who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid)
    loaded = exec_policy.load(project["config"])
    return {"policy": loaded.__dict__,
            "state": await exec_policy.state(conn, pid, loaded)}


@router.post("/projects/{pid}/policy/admit")
async def policy_admit(pid: str, body: PolicyIn,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid, "exec")
    loaded = exec_policy.load(project["config"])
    allowed, reason, retry = await exec_policy.admit(conn, pid, loaded)
    backoff = exec_policy.backoff_seconds(body.failures, loaded)
    return {"allowed": allowed, "reason": reason,
            "retry_after_seconds": retry, "backoff_seconds": backoff,
            "state": await exec_policy.state(conn, pid, loaded)}


# -------------------------------------------------------------------- exec
@router.get("/projects/{pid}/exec/jobs")
async def list_jobs(pid: str, who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"jobs": await jobs_store.list_jobs(conn, pid)}


@router.post("/projects/{pid}/exec/jobs", status_code=201)
async def create_job(pid: str, body: JobIn, request: Request,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid, "exec")
    try:
        job_id = await start_job(request.app, conn, project, body.spec,
                                 body.flow_id)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"cannot start job: {exc}") from exc
    return {"id": job_id}


@router.get("/exec/jobs/{job_id}")
async def get_job(job_id: str, who: rbac.Principal = Depends(principal),
                  conn: AsyncSession = Depends(db)):
    item = await jobs_store.get(conn, job_id)
    if item is None:
        raise HTTPException(404, "job not found")
    await _project(conn, who, item["project_id"])
    found = await conn.execute(
        select_rows(RunSession)
        .where(RunSession.run_id.in_(
            select(Run.id).where(Run.project_id == item["project_id"])))
        .order_by(RunSession.started_at.desc()).limit(200))
    sessions = as_rows(found)
    for session in sessions:
        # The column predates the generic name; the API speaks the new one.
        session["session_state"] = session.pop("harvest_state", "")
    return {"job": item, "sessions": sessions}


@router.post("/exec/jobs/{job_id}/actions")
async def job_action(job_id: str, body: ActionIn, request: Request,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    row = await jobs_store.get(conn, job_id)
    if row is None:
        raise HTTPException(404, "job not found")
    project = await _project(conn, who, row["project_id"], "exec")
    if body.action != "cancel":
        raise HTTPException(400, "only cancel is supported")
    config = project["config"]
    note = ""
    try:
        from ...adapters import registry
        adapter = registry.build(config.get("adapter", "none"),
                                 config.get("exec") or {})
        await asyncio.to_thread(adapter.cancel)
    except Exception as exc:  # noqa: BLE001
        # The job row is the stop signal the executor polls, so a platform
        # without a cancel endpoint (Kaggle) must not leave the job running.
        # Record why its session may outlive the job instead of refusing.
        note = f"platform session not stopped: {exc}"
    await jobs_store.cancel(conn, job_id, note)
    current = str((row.get("spec") or {}).get("current") or "").strip()
    if current:
        run = await runs_store.by_key(conn, row["project_id"], current)
        if run:
            await runs_store.update_summary(conn, run["id"], {"stop_requested": True})
    await conn.commit()
    return {"ok": True, "note": note}


@router.get("/projects/{pid}/refill")
async def get_refill(pid: str, who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid)
    cfg = project["config"]
    refill = dict(cfg.get("refill") or {})
    active = await jobs_store.active(conn, pid)
    last = await jobs_store.latest(conn, pid)
    max_steps = int(refill.get("max_steps") or refill.get("max_episodes")
                    or exec_refill.DEFAULT_MAX_STEPS)
    targets = exec_refill.tags(refill.get("targets") or refill.get("queue"))
    blacklist = set(exec_refill.tags(((last or {}).get("spec") or {}).get("blacklist")))
    current = str(((active or {}).get("spec") or {}).get("current") or "").lower()
    items = []
    for tag in targets:
        run = await runs_store.by_key(conn, pid, tag)
        summary = (run or {}).get("summary") or {}
        steps = summary.get("steps")
        if steps is None:
            steps = summary.get("episodes")
        try:
            steps_int = int(steps or 0)
        except (TypeError, ValueError):
            steps_int = 0
        items.append({
            "key": tag,
            "steps": steps_int,
            "max_steps": max_steps,
            "state": (run or {}).get("state") or "queued",
            "complete": exec_refill.is_complete(run, max_steps),
            "blacklisted": tag in blacklist,
            "current": tag == current,
        })
    return {
        "enabled": bool(refill.get("enabled")),
        "max_steps": max_steps,
        "max_hours": float(refill.get("max_hours")
                           or (cfg.get("exec") or {}).get("max_hours")
                           or exec_refill.DEFAULT_MAX_HOURS),
        "targets": targets,
        "active_job": active,
        "items": items,
    }


@router.patch("/projects/{pid}/refill")
async def patch_refill(pid: str, body: RefillPatchIn,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid, "exec")
    cfg = dict(project["config"])
    refill = dict(cfg.get("refill") or {})
    if body.enabled is not None:
        refill["enabled"] = bool(body.enabled)
    if body.targets is not None:
        refill["targets"] = exec_refill.tags(body.targets)
    if body.max_steps is not None:
        refill["max_steps"] = max(1, int(body.max_steps))
    if body.max_hours is not None:
        refill["max_hours"] = max(0.5, float(body.max_hours))
    cfg["refill"] = refill
    await projects_store.update(conn, pid, config=cfg)
    await conn.commit()
    return await get_refill(pid, who, conn)
