# SPDX-License-Identifier: AGPL-3.0-or-later

"""The project board: cards, their column and their position in it."""
from __future__ import annotations

import time
import uuid

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select, update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import row as as_row, rows as as_rows, select_rows
from .models import Task, User

WRITABLE = {"title", "body", "status", "priority", "assignee_id", "run_id",
            "position"}


async def get(conn, project_id: str, task_id: str) -> dict | None:
    return as_row(await conn.execute(
        select_rows(Task).where(Task.id == task_id,
                                Task.project_id == project_id)))


async def list_tasks(conn, project_id: str) -> list[dict]:
    """Board order: column position first, then creation time."""
    result = await conn.execute(
        select(*Task.__table__.c, User.name.label("assignee_name"),
               User.email.label("assignee_email"))
        .select_from(Task.__table__.outerjoin(
            User.__table__, User.id == Task.assignee_id))
        .where(Task.project_id == project_id)
        .order_by(Task.position, Task.created_at))
    return as_rows(result)


async def tail(conn, project_id: str, status: str) -> float:
    """The highest position in one column, 0 when the column is empty."""
    value = (await conn.execute(
        select(func.max(Task.position)).where(
            Task.project_id == project_id, Task.status == status))).scalar()
    return float(value or 0)


async def create(conn, project_id: str, title: str, body: str, status: str,
                 priority: int, assignee_id: str | None,
                 run_id: str | None, position: float,
                 created_by: str | None) -> str:
    task_id = uuid.uuid4().hex
    now = time.time()
    await conn.execute(sqlite_insert(Task).values(
        id=task_id, project_id=project_id, title=title, body=body,
        status=status, priority=priority, assignee_id=assignee_id,
        run_id=run_id, position=position, created_by=created_by,
        created_at=now, updated_at=now))
    return task_id


async def update(conn, project_id: str, task_id: str, **fields) -> None:
    values: dict = {}
    for name, value in fields.items():
        if name not in WRITABLE:
            raise ValueError(f"unknown task column {name!r}")
        values[name] = value
    values["updated_at"] = time.time()
    await conn.execute(sql_update(Task).where(
        Task.id == task_id, Task.project_id == project_id).values(**values))


async def delete(conn, project_id: str, task_id: str) -> None:
    await conn.execute(sql_delete(Task).where(
        Task.id == task_id, Task.project_id == project_id))