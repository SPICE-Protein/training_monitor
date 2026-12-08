# SPDX-License-Identifier: AGPL-3.0-or-later

"""Artifact versions, lineage, links and aliases."""
from __future__ import annotations

import asyncio
import os
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...store import (artifacts as artifacts_store, audit as audit_store,
                      evals as evals_store, runs as runs_store)
from ...store import settings as settings_store
from ...store import storage
from ..uploads import (UPLOAD_CHUNK, append_chunk, body_to_storage,
                       drop_upload, file_to_storage, finish_upload,
                       start_upload, upload_status)
from .schemas import (ArtifactIn, ArtifactLinkIn, ArtifactPresignIn,
                      ArtifactPromoteIn, ArtifactUploadStartIn)
from .access import _project, _run, _run_by_name, db, principal

def _artifact_limit() -> int | None:
    """The optional upload cap, in bytes; `None` means unlimited.

    Checkpoints are routinely larger than any fixed default, and the upload
    path streams the body to disk, so the default is no limit. An operator
    who needs a disk guard sets `SPICE_MONITOR_ARTIFACT_MAX_BYTES` to a
    positive byte count.
    """
    raw = os.environ.get("SPICE_MONITOR_ARTIFACT_MAX_BYTES", "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else None


ARTIFACT_MAX_BYTES = _artifact_limit()
router = APIRouter()

# --------------------------------------------------------------- artifacts
async def _artifact(conn, who: rbac.Principal, artifact_id: str,
                    need: str = "read") -> dict:
    item = await artifacts_store.get(conn, artifact_id)
    if item is None:
        raise HTTPException(404, "artifact not found")
    await _project(conn, who, item["project_id"], need)
    return item


async def _visible_project_ids(conn, who: rbac.Principal) -> set[str]:
    return {item["id"] for item in await rbac.visible_projects(conn, who)}


def _visible_link(row: dict, visible: set[str]) -> bool:
    """A link is visible only when its run's project is readable."""
    project = row.get("run_project_id")
    return not project or project in visible


async def _artifact_links(conn, who: rbac.Principal,
                          artifact_id: str) -> list[dict]:
    """Links on an artifact, minus runs in projects this principal cannot read."""
    visible = await _visible_project_ids(conn, who)
    return [row for row in await artifacts_store.links(conn, artifact_id)
            if _visible_link(row, visible)]


@router.get("/projects/{pid}/artifacts")
async def project_artifacts(pid: str, name: str = "", kind: str = "",
                            limit: int = 300,
                            who: rbac.Principal = Depends(principal),
                            conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    items = await artifacts_store.list_artifacts(conn, pid, name, kind, limit)
    visible = await _visible_project_ids(conn, who)
    for item in items:
        item["links"] = [row for row in item.get("links") or []
                        if _visible_link(row, visible)]
    return {"artifacts": items}


@router.post("/projects/{pid}/artifacts", status_code=201)
async def register_artifact(pid: str, body: ArtifactIn,
                            who: rbac.Principal = Depends(principal),
                            conn: AsyncSession = Depends(db)):
    """Register a version. A kernel with an ingest token may call this."""
    await _project(conn, who, pid, "ingest")
    run_id = ""
    if body.run:
        run = await _run_by_name(conn, pid, body.run)
        run_id = run["id"]
    try:
        item = await artifacts_store.register(
            conn, pid, body.name, kind=body.kind, uri=body.uri,
            sha256=body.sha256, size=body.size, meta=body.meta,
            version=body.version, run_id=run_id or None, role=body.role,
            created_by=who.user_id)
    except IntegrityError as exc:
        raise HTTPException(409, "that name and version already exists") from exc
    await conn.commit()
    item["links"] = await artifacts_store.links(conn, item["id"])
    return item


@router.post("/projects/{pid}/artifacts/upload", status_code=201)
async def upload_artifact(pid: str, request: Request, name: str,
                          kind: str = "file", run: str = "", role: str = "output",
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    """Store the raw request body as a blob and register it as a version.

    Raw bytes keep the client stdlib-only, matching the media endpoint.
    """
    await _project(conn, who, pid, "ingest")
    config = await settings_store.get(conn, "storage", {}) or {}
    try:
        backend = storage.build(config, request.app.state.db_path)
        sha, size, uri = await body_to_storage(
            request, request.app.state.db_path, backend, ARTIFACT_MAX_BYTES)
    except storage.StorageServiceError as exc:
        raise HTTPException(502, str(exc)) from exc
    except storage.StorageError as exc:
        raise HTTPException(400, str(exc)) from exc
    run_id = ""
    if run:
        run_id = (await _run_by_name(conn, pid, run))["id"]
    mime = (request.headers.get("content-type") or "application/octet-stream")
    mime = mime.split(";")[0].strip().lower() or "application/octet-stream"
    item = await artifacts_store.register(
        conn, pid, name, kind=kind, uri=uri, sha256=sha,
        size=size, meta={"mime": mime, "backend": backend.name},
        run_id=run_id or None, role=role, created_by=who.user_id)
    await conn.commit()
    item["links"] = await artifacts_store.links(conn, item["id"])
    return item


@router.get("/projects/{pid}/artifacts/storage")
async def artifact_storage(pid: str, request: Request,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    """What the UI needs to choose between a direct and a proxied upload."""
    await _project(conn, who, pid)
    config = await settings_store.get(conn, "storage", {}) or {}
    try:
        backend = storage.build(config, request.app.state.db_path)
    except storage.StorageError as exc:
        return {"backend": config.get("backend", "local"), "direct": False,
                "chunk_size": UPLOAD_CHUNK, "error": str(exc)}
    return {"backend": backend.name, "direct": backend.can_presign,
            "chunk_size": UPLOAD_CHUNK}


@router.post("/projects/{pid}/artifacts/presign", status_code=201)
async def presign_artifact(pid: str, body: ArtifactPresignIn, request: Request,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    """Return a signed PUT so the bytes bypass this server.

    Registration is a separate call, so the caller sends `uri` back with the
    name, size and mime once the object exists.
    """
    await _project(conn, who, pid, "ingest")
    config = await settings_store.get(conn, "storage", {}) or {}
    try:
        backend = storage.build(config, request.app.state.db_path)
    except storage.StorageError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not backend.can_presign:
        raise HTTPException(
            409, f"the {backend.name} backend does not support direct "
                 "uploads; post the bytes to /artifacts/upload instead")
    key = (f"uploads/{pid}/{uuid.uuid4().hex}/"
           f"{storage.safe_name(body.filename)}")
    try:
        target = await asyncio.to_thread(backend.presign_put, key, body.mime)
    except storage.StorageError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"direct": True, "uri": backend.uri(key),
            "upload": target.as_dict()}


@router.post("/projects/{pid}/artifacts/uploads", status_code=201)
async def start_chunked_upload(pid: str, body: ArtifactUploadStartIn,
                               request: Request,
                               who: rbac.Principal = Depends(principal),
                               conn: AsyncSession = Depends(db)):
    """Open a chunked upload, for bodies a proxy would refuse in one piece."""
    await _project(conn, who, pid, "ingest")
    return start_upload(request.app.state.db_path, pid, body.filename,
                        body.mime, body.size)


@router.get("/projects/{pid}/artifacts/uploads/{uid}")
async def chunked_upload_status(pid: str, uid: str, request: Request,
                                who: rbac.Principal = Depends(principal),
                                conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "ingest")
    return upload_status(request.app.state.db_path, uid, pid)


@router.put("/projects/{pid}/artifacts/uploads/{uid}")
async def send_chunk(pid: str, uid: str, request: Request, offset: int = 0,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    """Append raw bytes at `offset`; 409 carries the bytes already received."""
    await _project(conn, who, pid, "ingest")
    return await append_chunk(request.app.state.db_path, uid, offset, request,
                              pid)


@router.post("/projects/{pid}/artifacts/uploads/{uid}/finish",
             status_code=201)
async def finish_chunked_upload(pid: str, uid: str, body: ArtifactIn,
                                request: Request,
                                who: rbac.Principal = Depends(principal),
                                conn: AsyncSession = Depends(db)):
    """Hash the assembled file, send it to the backend and register it."""
    await _project(conn, who, pid, "ingest")
    db_path = request.app.state.db_path
    meta, sha, size, part = finish_upload(db_path, uid, pid)
    config = await settings_store.get(conn, "storage", {}) or {}
    try:
        backend = storage.build(config, db_path)
        uri = await file_to_storage(part, sha, backend, keep=True)
    except storage.StorageServiceError as exc:
        raise HTTPException(502, str(exc)) from exc
    except storage.StorageError as exc:
        raise HTTPException(400, str(exc)) from exc
    run_id = ""
    if body.run:
        run_id = (await _run_by_name(conn, pid, body.run))["id"]
    mime = (str(body.meta.get("mime") or "") or
            str(meta.get("mime") or "") or "application/octet-stream")
    item = await artifacts_store.register(
        conn, pid, body.name, kind=body.kind, uri=uri, sha256=sha, size=size,
        meta={**body.meta, "mime": mime, "backend": backend.name},
        version=body.version, run_id=run_id or None, role=body.role,
        created_by=who.user_id)
    await conn.commit()
    drop_upload(db_path, uid, pid)
    item["links"] = await artifacts_store.links(conn, item["id"])
    return item


@router.delete("/projects/{pid}/artifacts/uploads/{uid}", status_code=204)
async def cancel_chunked_upload(pid: str, uid: str, request: Request,
                                who: rbac.Principal = Depends(principal),
                                conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "ingest")
    drop_upload(request.app.state.db_path, uid, pid)


@router.get("/projects/{pid}/artifacts/{aid}/download")
async def download_artifact(pid: str, aid: str, request: Request,
                            who: rbac.Principal = Depends(principal),
                            conn: AsyncSession = Depends(db)):
    """Follow the artifact's URI: redirect to S3, stream local or HF."""
    item = await _artifact(conn, who, aid)
    if item["project_id"] != pid:
        raise HTTPException(404, "artifact not found")
    uri = str(item.get("uri") or "")
    if not uri:
        raise HTTPException(404, "this artifact has no stored bytes")
    filename = storage.safe_name(item.get("name") or "artifact")
    mime = str((item.get("meta") or {}).get("mime") or
               "application/octet-stream")
    if uri.startswith(("http://", "https://")):
        return RedirectResponse(uri, status_code=302)
    config = await settings_store.get(conn, "storage", {}) or {}
    try:
        backend, key = storage.resolve(uri, config,
                                      request.app.state.db_path)
        if backend.scheme == "s3":
            url = await asyncio.to_thread(backend.presign_get, key)
            return RedirectResponse(url, status_code=302)
        path = await asyncio.to_thread(backend.local_file, key)
    except storage.StorageError as exc:
        raise HTTPException(502, str(exc)) from exc
    if not path:
        raise HTTPException(404, "artifact bytes are missing")
    return FileResponse(path, media_type=mime, filename=filename,
                        headers={"Cache-Control": "private, max-age=3600"})


@router.get("/projects/{pid}/artifacts/{aid}")
async def get_artifact(pid: str, aid: str,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    item = await _artifact(conn, who, aid)
    if item["project_id"] != pid:
        raise HTTPException(404, "artifact not found")
    item["links"] = await _artifact_links(conn, who, aid)
    return item


@router.post("/projects/{pid}/artifacts/{aid}/promote")
async def promote_artifact(pid: str, aid: str, body: ArtifactPromoteIn,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    """Move a version to a lifecycle stage, optionally behind a gate.

    The gate reads the producing run's summary metric or a finished LLM eval
    run, so "production" can mean "beat this number", not "someone clicked".
    """
    await _project(conn, who, pid, "manage")
    item = await _artifact(conn, who, aid)
    if item["project_id"] != pid:
        raise HTTPException(404, "artifact not found")
    stage = (body.stage or "").strip().lower()
    if stage not in artifacts_store.STAGES:
        raise HTTPException(
            400, f"stage must be one of {', '.join(artifacts_store.STAGES)}")

    gate: dict = {}
    if body.metric:
        if not item.get("run_id"):
            raise HTTPException(400, "this artifact has no producing run to gate on")
        run = await runs_store.get(conn, item["run_id"])
        value = ((run or {}).get("summary") or {}).get(body.metric)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise HTTPException(
                409, f"the producing run has no numeric {body.metric!r}")
        if body.minimum is not None and value < body.minimum:
            raise HTTPException(
                409, f"gate failed: {body.metric} is {value:g}, below {body.minimum:g}")
        if body.maximum is not None and value > body.maximum:
            raise HTTPException(
                409, f"gate failed: {body.metric} is {value:g}, above {body.maximum:g}")
        gate.update(metric=body.metric, value=float(value))
    if body.eval_run:
        run = await evals_store.get_run(conn, body.eval_run)
        if run is None or run["project_id"] != pid:
            raise HTTPException(404, "eval run not found")
        if run["state"] != "complete":
            raise HTTPException(409, f"eval run is {run['state']}, not complete")
        mean = run.get("mean_score")
        if mean is None:
            raise HTTPException(409, "the eval run has no scored results")
        if body.min_score is not None and mean < body.min_score:
            raise HTTPException(
                409, f"gate failed: mean score is {mean:g}, below {body.min_score:g}")
        gate.update(eval_run=body.eval_run, mean_score=float(mean))
    await artifacts_store.set_stage(conn, pid, aid, stage, note=body.note,
                                    updated_by=who.user_id)
    await audit_store.write(conn, who.user_id, "artifact.promote", aid,
                            {"stage": stage, "note": body.note, **gate})
    await conn.commit()
    return {"artifact_id": aid, "stage": stage, "gate": gate}


@router.get("/projects/{pid}/artifacts/{aid}/lineage")
async def artifact_lineage(pid: str, aid: str, depth: int = 3,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    item = await _artifact(conn, who, aid)
    if item["project_id"] != pid:
        raise HTTPException(404, "artifact not found")
    graph = await artifacts_store.lineage(conn, aid, depth=max(1, min(depth, 6)))
    visible = await _visible_project_ids(conn, who)
    kept = {node["id"] for node in graph["nodes"]
            if not node.get("project_id") or node["project_id"] in visible}
    graph["nodes"] = [node for node in graph["nodes"] if node["id"] in kept]
    graph["edges"] = [edge for edge in graph["edges"]
                      if edge["from"] in kept and edge["to"] in kept]
    return graph


@router.delete("/projects/{pid}/artifacts/{aid}", status_code=204)
async def delete_artifact(pid: str, aid: str,
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    item = await _artifact(conn, who, aid, "write")
    if item["project_id"] != pid:
        raise HTTPException(404, "artifact not found")
    await artifacts_store.delete(conn, aid)
    await conn.commit()


@router.post("/projects/{pid}/artifacts/{aid}/links", status_code=201)
async def link_artifact(pid: str, aid: str, body: ArtifactLinkIn,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    """Link a version to a run in `pid`.

    The artifact may live in another project: using it as an input needs
    read access there, claiming it as an output needs write access, and the
    caller always needs write access to the run's own project.
    """
    await _project(conn, who, pid, "write")
    item = await artifacts_store.get(conn, aid)
    if item is None:
        raise HTTPException(404, "artifact not found")
    role = body.role if body.role in artifacts_store.ROLES else "output"
    if item["project_id"] != pid:
        await _project(conn, who, item["project_id"],
                       "write" if role == "output" else "read")
    run = await _run_by_name(conn, pid, body.run)
    await artifacts_store.link(conn, aid, run["id"], role)
    await conn.commit()
    return {"ok": True}


@router.delete("/projects/{pid}/artifacts/{aid}/links", status_code=204)
async def unlink_artifact(pid: str, aid: str, run: str, role: str = "output",
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    item = await artifacts_store.get(conn, aid)
    if item is None:
        raise HTTPException(404, "artifact not found")
    if item["project_id"] != pid:
        await _project(conn, who, item["project_id"], "read")
    found = await _run_by_name(conn, pid, run)
    await artifacts_store.unlink(conn, aid, found["id"], role)
    await conn.commit()


@router.put("/projects/{pid}/artifacts/{aid}/aliases/{alias}")
async def set_artifact_alias(pid: str, aid: str, alias: str,
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    """Point a moving label such as `best` or `prod` at this version."""
    await _project(conn, who, pid, "write")
    item = await artifacts_store.get(conn, aid)
    if item is None or item["project_id"] != pid:
        raise HTTPException(404, "artifact not found")
    try:
        item = await artifacts_store.set_alias(conn, pid, aid, alias)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await conn.commit()
    item["links"] = await _artifact_links(conn, who, aid)
    return item


@router.delete("/projects/{pid}/artifacts/{aid}/aliases/{alias}",
               status_code=204)
async def remove_artifact_alias(pid: str, aid: str, alias: str,
                                who: rbac.Principal = Depends(principal),
                                conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    item = await artifacts_store.get(conn, aid)
    if item is None or item["project_id"] != pid:
        raise HTTPException(404, "artifact not found")
    await artifacts_store.remove_alias(conn, pid, aid, alias)
    await conn.commit()


@router.get("/projects/{pid}/aliases/{name}/{alias}")
async def resolve_artifact_alias(pid: str, name: str, alias: str,
                                 who: rbac.Principal = Depends(principal),
                                 conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    item = await artifacts_store.resolve_alias(conn, pid, name, alias)
    if item is None:
        raise HTTPException(404, "no artifact carries that alias")
    item["links"] = await _artifact_links(conn, who, item["id"])
    return item


@router.get("/runs/{run_id}/artifacts")
async def run_artifacts(run_id: str, who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    run = await _run(conn, who, run_id)
    data = await artifacts_store.for_run(conn, run_id)
    visible = await _visible_project_ids(conn, who)
    for bucket in ("inputs", "outputs"):
        data[bucket] = [item for item in data[bucket]
                        if not item.get("project_id")
                        or item["project_id"] in visible]
    return {"run": {"id": run["id"], "key": run["key"],
                    "project_id": run["project_id"]}, **data}


@router.get("/artifacts/{aid}/model-card")
async def artifact_model_card(aid: str, format: str = "json",
                              who: rbac.Principal = Depends(principal),
                              conn: AsyncSession = Depends(db)):
    """Generate a Model Card summarizing provenance, datasets, lineage and metrics."""
    item = await _artifact(conn, who, aid)
    lineage = await artifacts_store.lineage(conn, aid)
    stage = await artifacts_store.stage_for(conn, aid)
    producer_run = None
    for link in lineage.get("links") or []:
        if link.get("artifact_id") == aid and link.get("role") == "output" and link.get("run_id"):
            producer_run = await runs_store.get(conn, link["run_id"])
            break
    cfg = (producer_run or {}).get("config") or {}
    prov = cfg.get("provenance") or {}
    summary = (producer_run or {}).get("summary") or {}
    card = {
        "artifact": {
            "id": item["id"],
            "name": item["name"],
            "version": item["version"],
            "kind": item["kind"],
            "sha256": item.get("sha256"),
            "size": item.get("size"),
            "stage": stage or "candidate",
        },
        "training": {
            "run_key": (producer_run or {}).get("key"),
            "state": (producer_run or {}).get("state"),
            "summary": summary,
            "config": {k: v for k, v in cfg.items() if k != "provenance"},
        },
        "provenance": {
            "git_commit": prov.get("git_commit"),
            "git_branch": prov.get("git_branch"),
            "python": prov.get("python"),
            "gpus": prov.get("gpus"),
            "packages": prov.get("packages"),
        },
        "lineage_counts": {
            "nodes": len(lineage.get("artifacts") or []),
            "runs": len(lineage.get("runs") or []),
            "links": len(lineage.get("links") or []),
        },
    }
    if format.lower() in ("md", "markdown"):
        lines = [
            f"# Model Card: {item['name']} v{item['version']}",
            "",
            f"- **Kind**: `{item['kind']}`",
            f"- **Stage**: `{card['artifact']['stage']}`",
            f"- **SHA256**: `{item.get('sha256') or 'n/a'}`",
            "",
            "## Training",
            f"- **Producer Run**: `{card['training']['run_key'] or 'n/a'}` ({card['training']['state'] or 'n/a'})",
            f"- **Summary**: `{summary}`",
            "",
            "## Provenance",
            f"- **Git Commit**: `{prov.get('git_commit') or 'n/a'}`",
            f"- **GPUs**: `{prov.get('gpus') or 'n/a'}`",
            "",
            "## Lineage",
            f"- Connected artifacts: {card['lineage_counts']['nodes']}, runs: {card['lineage_counts']['runs']}",
        ]
        return {"format": "markdown", "markdown": "\n".join(lines), "card": card}
    return card
