# SPDX-License-Identifier: AGPL-3.0-or-later

"""Reports, publishing and public exports."""
from __future__ import annotations
import asyncio
import time
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...store import blobs, media, reports as reports_store
from ...store.db import row as as_row
from ...store.models import Project
from .schemas import PublishIn, ReportIn
from .access import _project, db, principal

router = APIRouter()

# ----------------------------------------------------------------- reports
async def _store_report(conn, project: dict, report: dict) -> dict:
    """Freeze the panels' data into the document."""
    doc = dict(report.get("doc") or {})
    doc["data"] = await reports_store.snapshot(
        conn, project["id"], list(doc.get("runs") or []),
        list(doc.get("panels") or []))
    doc["published_at"] = time.time()
    return doc


@router.get("/projects/{pid}/reports")
async def project_reports(pid: str, who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"reports": await reports_store.list_reports(conn, pid)}


@router.post("/projects/{pid}/reports", status_code=201)
async def create_report(pid: str, body: ReportIn,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    report = await reports_store.create(conn, pid, body.name, body.doc,
                                        title=body.title,
                                        created_by=who.user_id)
    await conn.commit()
    return report


@router.get("/projects/{pid}/reports/{rid}")
async def get_report(pid: str, rid: str,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    report = await reports_store.get(conn, rid)
    if report is None or report["project_id"] != pid:
        raise HTTPException(404, "report not found")
    return report


@router.put("/projects/{pid}/reports/{rid}")
async def update_report(pid: str, rid: str, body: ReportIn,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    existing = await reports_store.get(conn, rid)
    if existing is None or existing["project_id"] != pid:
        raise HTTPException(404, "report not found")
    report = await reports_store.update(conn, rid, name=body.name,
                                        title=body.title, doc=body.doc)
    await conn.commit()
    return report


@router.delete("/projects/{pid}/reports/{rid}", status_code=204)
async def delete_report(pid: str, rid: str,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    existing = await reports_store.get(conn, rid)
    if existing is None or existing["project_id"] != pid:
        raise HTTPException(404, "report not found")
    await reports_store.delete(conn, rid)
    await conn.commit()


@router.get("/projects/{pid}/reports/{rid}/preview")
async def preview_report(pid: str, rid: str,
                         who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid)
    report = await reports_store.get(conn, rid)
    if report is None or report["project_id"] != pid:
        raise HTTPException(404, "report not found")
    return {"doc": await _store_report(conn, project, report)}


@router.get("/projects/{pid}/reports/{rid}/export")
async def export_report(pid: str, rid: str, request: Request,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    """One self-contained HTML file: frozen numbers, inline SVG, inline images.

    Printing the file to PDF is the PDF export; the page carries no script
    and no link back to this server.
    """
    from .. import report_export

    project = await _project(conn, who, pid)
    report = await reports_store.get(conn, rid)
    if report is None or report["project_id"] != pid:
        raise HTTPException(404, "report not found")
    doc = await _store_report(conn, project, report)
    root = blobs.root_for(request.app.state.db_path)
    page = await asyncio.to_thread(report_export.render, report, project, doc,
                                   root)
    name = (report.get("name") or "report").replace('"', "")
    return HTMLResponse(page, headers={
        "Content-Disposition": f'attachment; filename="{name}.html"'})


@router.post("/projects/{pid}/reports/{rid}/publish")
async def publish_report(pid: str, rid: str, body: PublishIn,
                         who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    """Freeze the current numbers and hand out a link.

    The token is returned once; the row keeps only its hash, so a lost link
    is replaced by publishing again.
    """
    project = await _project(conn, who, pid, "write")
    report = await reports_store.get(conn, rid)
    if report is None or report["project_id"] != pid:
        raise HTTPException(404, "report not found")
    doc = await _store_report(conn, project, report)
    await reports_store.update(conn, rid, doc=doc)
    token = await reports_store.publish(conn, rid, body.expires_days)
    await conn.commit()
    fresh = await reports_store.get(conn, rid) or {}
    return {"token": token, "path": f"/r/{token}",
            "expires_at": fresh.get("share_expires_at")}


@router.post("/projects/{pid}/reports/{rid}/unpublish", status_code=204)
async def unpublish_report(pid: str, rid: str,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    report = await reports_store.get(conn, rid)
    if report is None or report["project_id"] != pid:
        raise HTTPException(404, "report not found")
    await reports_store.unpublish(conn, rid)
    await conn.commit()


@router.get("/public/reports/{token}")
async def public_report(token: str, conn: AsyncSession = Depends(db)):
    """The only anonymous read: a published report, by its bearer link.

    Nothing from the project is fetched here. A share page shows the
    snapshot taken at publish time, so revoking it is one row update.
    """
    report = await reports_store.by_token(conn, token)
    if report is None:
        raise HTTPException(404, "report not found")
    project = as_row(await conn.execute(
        select(Project.name, Project.slug)
        .where(Project.id == report["project_id"])))
    return {"report": report,
            "project": {"name": project["name"], "slug": project["slug"]}
            if project else {"name": "", "slug": ""}}


@router.get("/public/reports/{token}/export")
async def public_report_export(token: str, request: Request,
                               conn: AsyncSession = Depends(db)):
    """The share page's own file: the frozen snapshot, no login, no script."""
    from .. import report_export

    report = await reports_store.by_token(conn, token)
    if report is None:
        raise HTTPException(404, "report not found")
    project = as_row(await conn.execute(
        select(Project.name, Project.slug)
        .where(Project.id == report["project_id"])))
    doc = report.get("doc") or {}
    page = await asyncio.to_thread(report_export.render, report,
                                   dict(project) if project else {}, doc,
                                   blobs.root_for(request.app.state.db_path))
    name = (report.get("name") or "report").replace('"', "")
    return HTMLResponse(page, headers={
        "Content-Disposition": f'attachment; filename="{name}.html"'})


@router.get("/public/reports/{token}/media/{media_id}")
async def public_report_media(token: str, media_id: str, request: Request,
                              conn: AsyncSession = Depends(db)):
    """Bytes for a figure a published report shows.

    The lookup is bounded by the snapshot: only media attached to a run the
    report froze can be read through this link, so it cannot become a general
    media door.
    """
    report = await reports_store.by_token(conn, token)
    if report is None:
        raise HTTPException(404, "report not found")
    row = await media.get(conn, media_id)
    if row is None:
        raise HTTPException(404, "media not found")
    run_ids = {run.get("id") for run in
               ((report.get("doc") or {}).get("data") or {}).get("runs") or []}
    if row["run_id"] not in run_ids:
        raise HTTPException(404, "media not found")
    root = blobs.root_for(request.app.state.db_path)
    data = await asyncio.to_thread(blobs.read, root, row["sha256"])
    if data is None:
        raise HTTPException(404, "media bytes are missing")
    return Response(content=data, media_type=row["mime"], headers={
        "Cache-Control": "public, max-age=3600",
        "Content-Disposition": "inline"})
