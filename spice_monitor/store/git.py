# SPDX-License-Identifier: AGPL-3.0-or-later

"""The Git repository attached to a project workspace."""
from __future__ import annotations

import time

from sqlalchemy import delete as sql_delete
from sqlalchemy import update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import row as as_row, rows as as_rows, select_rows
from .models import GitSync

RUNNING = ("cloning", "pulling")


async def get(conn, project_id: str) -> dict | None:
    return as_row(await conn.execute(
        select_rows(GitSync).where(GitSync.project_id == project_id)))


async def start(conn, project_id: str, url: str, branch: str, directory: str,
                state: str, user_id: str | None) -> dict:
    """Record a sync before its clone or pull starts."""
    now = time.time()
    await conn.execute(sqlite_insert(GitSync).values(
        project_id=project_id, url=url, branch=branch, directory=directory,
        state=state, commit="", error="", updated_by=user_id,
        started_at=now, ended_at=None, updated_at=now,
    ).on_conflict_do_update(
        index_elements=["project_id"],
        set_={"url": url, "branch": branch, "directory": directory,
              "state": state, "error": "", "updated_by": user_id,
              "started_at": now, "ended_at": None, "updated_at": now}))
    return await get(conn, project_id) or {}


async def finish(conn, project_id: str, state: str, *, commit: str | None = None,
                 error: str = "") -> None:
    now = time.time()
    values: dict = {"state": state, "error": error[:4000], "ended_at": now,
                    "updated_at": now}
    if commit is not None:
        values["commit"] = commit
    await conn.execute(sql_update(GitSync).where(
        GitSync.project_id == project_id).values(**values))


async def delete(conn, project_id: str) -> None:
    await conn.execute(sql_delete(GitSync).where(
        GitSync.project_id == project_id))


async def reset_running(conn) -> int:
    """Mark syncs a previous server process left running as failed."""
    now = time.time()
    result = await conn.execute(sql_update(GitSync).where(
        GitSync.state.in_(RUNNING)).values(
        state="failed", ended_at=now, updated_at=now,
        error="the server restarted while this sync was running; retry it"))
    return int(result.rowcount or 0)


async def list_all(conn) -> list[dict]:
    return as_rows(await conn.execute(select_rows(GitSync)))
