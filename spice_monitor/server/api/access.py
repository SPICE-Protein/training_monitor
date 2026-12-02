# SPDX-License-Identifier: AGPL-3.0-or-later

"""Session, token and project access checks shared by every v1 route.

Every route that touches a project goes through `_project`, which returns 404
when the principal has no access. A caller learns nothing about projects it
cannot see.
"""
from __future__ import annotations

import json

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import rbac, sessions
from ...store import projects as projects_store, runs as runs_store
from ...store import users as users_store
from ...store.db import connect


async def db(request: Request):
    conn = connect(request.app.state.db_path)
    try:
        yield conn
    finally:
        await conn.close()


async def _token_principal(conn, plaintext: str) -> rbac.Principal:
    """The principal a plaintext API token names, or 401."""
    row = await sessions.token_row(conn, plaintext)
    if row is None:
        raise HTTPException(401, "bad token")
    user = await users_store.get(conn, row["user_id"])
    if user is None or user["disabled"]:
        raise HTTPException(401, "bad token")
    return rbac.Principal(user_id=row["user_id"],
                          is_admin=bool(user["is_admin"]),
                          scopes=set(row["scopes"]),
                          token_project=row["project_id"])


async def principal(request: Request,
                    conn: AsyncSession = Depends(db)) -> rbac.Principal:
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        return await _token_principal(conn, header[7:].strip())
    cookie = request.cookies.get("spice_session", "")
    user = await sessions.session_user(conn, cookie) if cookie else None
    if user is None:
        raise HTTPException(401, "not signed in")
    return rbac.Principal(user_id=user["id"], is_admin=bool(user["is_admin"]))


def _admin(who: rbac.Principal = Depends(principal)) -> rbac.Principal:
    # An API token of an administrator is still an administrator; scopes do
    # not narrow who may issue invitations.
    if not (who.is_admin and who.user_id):
        raise HTTPException(403, "administrator access required")
    return who


async def _project(conn, who: rbac.Principal, pid: str,
                   need: str = "read") -> dict:
    found = await projects_store.get(conn, pid)
    if found is None or found["archived"]:
        raise HTTPException(404, "project not found")
    if not await rbac.allows(conn, who, pid, need):
        raise HTTPException(404, "project not found")
    out = dict(found)
    try:
        out["config"] = json.loads(out["config"] or "{}")
    except ValueError:
        out["config"] = {}
    return out


async def _run(conn, who: rbac.Principal, run_id: str) -> dict:
    run = await runs_store.get(conn, run_id)
    if run is None:
        raise HTTPException(404, "run not found")
    if not await rbac.may_read_run(conn, who, run):
        raise HTTPException(404, "run not found")
    return run


async def _run_by_name(conn, pid: str, ref: str) -> dict:
    """Accept a run id or a run key inside the project."""
    run = (await runs_store.get(conn, ref)) if ref else None
    if run is None or run["project_id"] != pid:
        run = await runs_store.by_key(conn, pid, ref)
    if run is None or run["project_id"] != pid:
        raise HTTPException(404, "run not found")
    return run
