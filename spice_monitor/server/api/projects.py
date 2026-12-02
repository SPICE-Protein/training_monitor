# SPDX-License-Identifier: AGPL-3.0-or-later

"""Project CRUD, run sharing and project membership."""
from __future__ import annotations
import json
import time
import uuid
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...exec.flow.defaults import default_for
from ...store import audit as audit_store, flows as flows_store, projects as projects_store, runs as runs_store, users as users_store
from .schemas import MemberIn, ProjectIn, ProjectPatch
from .access import _project, db, principal

router = APIRouter()

# ---------------------------------------------------------------- projects
@router.get("/projects")
async def list_projects(who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    rows = await rbac.visible_projects(conn, who)
    for row in rows:
        try:
            row["config"] = json.loads(row["config"] or "{}")
        except ValueError:
            row["config"] = {}
    return {"projects": rows}


@router.get("/shared/runs")
async def list_shared_runs(who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    if not who.user_id or not who.may("read"):
        return {"runs": []}
    found = await runs_store.shared_with(conn, who.user_id)
    if who.token_project:
        # Same bound as reading the run itself: a project token cannot
        # enumerate grants that point outside its project.
        found = [row for row in found
                 if row["project_id"] == who.token_project]
    return {"runs": found}


@router.post("/projects", status_code=201)
async def create_project(body: ProjectIn,
                         who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    if not await rbac.org_allows(conn, who, body.org_id, "manage"):
        raise HTTPException(404, "org not found")
    pid = uuid.uuid4().hex
    now = time.time()
    try:
        await projects_store.create(
            conn, pid, body.org_id, body.slug.lower(), body.name,
            body.description, body.kind, body.config, who.user_id, now)
    except IntegrityError as exc:
        raise HTTPException(409, "slug already used in this org") from exc
    await flows_store.create(conn, pid, "failed",
                             default_for("session.failed"))
    harvest_id = await flows_store.create(conn, pid, "harvest",
                                          default_for("harvest.done"))
    await audit_store.write(conn, who.user_id, "project.create", pid,
                            {"slug": body.slug.lower(), "name": body.name})
    await projects_store.update(conn, pid, flow_id=harvest_id)
    await conn.commit()
    return {"id": pid, "slug": body.slug.lower(), "flow_id": harvest_id}


@router.get("/projects/{pid}")
async def get_project(pid: str, who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    return {"project": await _project(conn, who, pid)}


@router.patch("/projects/{pid}")
async def patch_project(pid: str, body: ProjectPatch,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    fields: dict = {}
    for name in ("name", "description"):
        value = getattr(body, name)
        if value is not None:
            fields[name] = value
    if body.config is not None:
        fields["config"] = body.config
    if body.archived is not None:
        fields["archived"] = int(body.archived)
    if fields:
        await projects_store.update(conn, pid, **fields)
        await audit_store.write(
            conn, who.user_id, "project.update", pid,
            {name: fields[name] for name in ("name", "description", "archived")
             if name in fields}
            | ({"config": True} if "config" in fields else {}))
        await conn.commit()
    return {"project": await _project(conn, who, pid)}


@router.delete("/projects/{pid}")
async def archive_project(pid: str, who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    await projects_store.archive(conn, pid)
    await audit_store.write(conn, who.user_id, "project.archive", pid)
    await conn.commit()
    return {"ok": True}


@router.get("/projects/{pid}/members")
async def project_members(pid: str, who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"members": await projects_store.members(conn, pid)}


@router.post("/projects/{pid}/members", status_code=201)
async def add_project_member(pid: str, body: MemberIn,
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    user = await users_store.find_by_email(conn, body.email)
    if user is None:
        raise HTTPException(404, "no user with that email")
    if body.role not in ("viewer", "editor"):
        raise HTTPException(400, "project role must be viewer or editor")
    await rbac.set_project_member(conn, pid, user["id"], body.role)
    await audit_store.write(conn, who.user_id, "project.member_add", pid,
                            {"user_id": user["id"], "email": body.email,
                             "role": body.role})
    await conn.commit()
    return {"ok": True}


@router.delete("/projects/{pid}/members/{user_id}")
async def remove_project_member(pid: str, user_id: str,
                                who: rbac.Principal = Depends(principal),
                                conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    await rbac.drop_project_member(conn, pid, user_id)
    await audit_store.write(conn, who.user_id, "project.member_remove", pid,
                            {"user_id": user_id})
    await conn.commit()
    return {"ok": True}
