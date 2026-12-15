# SPDX-License-Identifier: AGPL-3.0-or-later

"""Run rows: one per tracked thing (a model, a sweep trial, a lineage)."""
from __future__ import annotations

import json
import time
import uuid

from sqlalchemy import delete, func, select, update

from .db import row, rows, select_rows
from .models import (Annotation, Metric, Project, Run, RunGrant, RunSession,
                     RunTable)

JSON_FIELDS = ("config", "summary", "tags")
WRITABLE = {"name", "state", "config", "summary", "tags", "color", "adapter",
            "external_id", "notes", "heartbeat_at"}


def _decode(item: dict | None) -> dict | None:
    if item is None:
        return None
    for field in JSON_FIELDS:
        try:
            item[field] = json.loads(item.get(field) or "{}")
        except ValueError:
            item[field] = [] if field == "tags" else {}
    return item


async def upsert(conn, project_id: str, key: str, **fields) -> str:
    """Create or update the run named `key` inside a project. Returns its id."""
    now = time.time()
    run_id = (await conn.execute(
        select(Run.id).where(Run.project_id == project_id, Run.key == key)
    )).scalar_one_or_none()
    if run_id is None:
        run_id = uuid.uuid4().hex
        conn.add(Run(id=run_id, project_id=project_id, key=key, name=key,
                     created_at=now, updated_at=now))
    values = {"updated_at": now}
    for name, value in fields.items():
        if name not in WRITABLE:
            raise ValueError(f"unknown run column {name!r}")
        values[name] = json.dumps(value) if name in JSON_FIELDS else value
    await conn.execute(update(Run).where(Run.id == run_id).values(**values))
    return run_id


async def touch(conn, run_id: str) -> None:
    now = time.time()
    await conn.execute(update(Run).where(Run.id == run_id).values(
        heartbeat_at=now, updated_at=now))


async def get(conn, run_id: str) -> dict | None:
    return _decode(row(await conn.execute(
        select_rows(Run).where(Run.id == run_id))))


async def by_key(conn, project_id: str, key: str) -> dict | None:
    return _decode(row(await conn.execute(
        select_rows(Run).where(Run.project_id == project_id, Run.key == key))))


async def list_runs(conn, project_id: str, limit: int = 500) -> list[dict]:
    result = await conn.execute(
        select_rows(Run).where(Run.project_id == project_id)
        .order_by(Run.updated_at.desc()).limit(limit))
    return [_decode(item) for item in rows(result)]


async def shared_with(conn, user_id: str, limit: int = 200) -> list[dict]:
    """Runs another project granted this account read access to."""
    result = await conn.execute(
        select(*Run.__table__.c, Project.name.label("project_name"),
               Project.slug.label("project_slug"))
        .select_from(
            Run.__table__
            .join(RunGrant.__table__, RunGrant.run_id == Run.id)
            .join(Project.__table__, Project.id == Run.project_id))
        .where(RunGrant.user_id == user_id, Project.archived == 0)
        .order_by(Run.updated_at.desc()).limit(max(1, min(limit, 500))))
    return [_decode(item) for item in rows(result)]


async def update_summary(conn, run_id: str, patch: dict) -> None:
    current = (await conn.execute(
        select(Run.summary).where(Run.id == run_id))).scalar_one_or_none()
    summary = {}
    try:
        summary = json.loads(current or "{}")
    except ValueError:
        summary = {}
    merged_patch = dict(patch)
    if isinstance(merged_patch.get("progress"), dict):
        bars = dict(summary.get("progress") or {})
        for key, item in merged_patch["progress"].items():
            if item is None:
                bars.pop(key, None)
            else:
                bars[key] = item
        merged_patch["progress"] = bars
    summary.update(merged_patch)
    await conn.execute(update(Run).where(Run.id == run_id).values(
        summary=json.dumps(summary), updated_at=time.time()))


async def count(conn, project_id: str, state: str = "") -> int:
    stmt = select(func.count()).select_from(Run).where(
        Run.project_id == project_id)
    if state:
        stmt = stmt.where(Run.state == state)
    return int((await conn.execute(stmt)).scalar() or 0)


async def delete(conn, run_id: str) -> None:
    for model in (Metric, RunTable, Annotation, RunSession):
        await conn.execute(delete(model).where(model.run_id == run_id))
    await conn.execute(delete(Run).where(Run.id == run_id))