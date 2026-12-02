# SPDX-License-Identifier: AGPL-3.0-or-later

"""Project rows and their per-project guest list."""
from __future__ import annotations

import json

from sqlalchemy import select, update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import row as as_row, rows as as_rows, select_rows
from .models import Project, ProjectMember, User

WRITABLE = {"name", "description", "config", "archived", "flow_id", "kind"}


async def get(conn, project_id: str) -> dict | None:
    return as_row(await conn.execute(
        select_rows(Project).where(Project.id == project_id)))


async def create(conn, project_id: str, org_id: str, slug: str, name: str,
                 description: str, kind: str, config: dict,
                 created_by: str | None, created_at: float) -> None:
    await conn.execute(sqlite_insert(Project).values(
        id=project_id, org_id=org_id, slug=slug, name=name,
        description=description, kind=kind, config=json.dumps(config),
        created_by=created_by, created_at=created_at))


async def update(conn, project_id: str, **fields) -> None:
    values: dict = {}
    for name, value in fields.items():
        if name not in WRITABLE:
            raise ValueError(f"unknown project column {name!r}")
        values[name] = json.dumps(value) if name == "config" else value
    if values:
        await conn.execute(sql_update(Project).where(Project.id == project_id)
                           .values(**values))


async def archive(conn, project_id: str) -> None:
    await conn.execute(sql_update(Project).where(Project.id == project_id)
                       .values(archived=1))


async def list_all(conn) -> list[dict]:
    """Every live project, for background work that has no signed-in user."""
    result = await conn.execute(
        select_rows(Project).where(Project.archived == 0)
        .order_by(Project.created_at))
    return as_rows(result)


async def members(conn, project_id: str) -> list[dict]:
    result = await conn.execute(
        select(User.id, User.email, User.name, ProjectMember.role)
        .select_from(ProjectMember.__table__.join(
            User.__table__, User.id == ProjectMember.user_id))
        .where(ProjectMember.project_id == project_id))
    return as_rows(result)