# SPDX-License-Identifier: AGPL-3.0-or-later

"""Executor jobs: one row per refill run a project asked for.

The executor, the run DAG runtime and the API all read and write the same
row, so the transitions live here instead of in three call sites.
"""
from __future__ import annotations

import json
import time
import uuid

from sqlalchemy import select, update as sql_update

from .db import row as as_row, rows as as_rows, select_rows
from .models import ExecJob

TERMINAL = ("done", "failed", "stopped", "canceled")
ACTIVE = ("queued", "running")


def _decode(item: dict | None) -> dict | None:
    if item is None:
        return None
    try:
        item["spec"] = json.loads(item.get("spec") or "{}")
    except ValueError:
        item["spec"] = {}
    return item


async def create(conn, project_id: str, spec: dict,
                 flow_id: str | None = None,
                 job_id: str | None = None) -> str:
    job_id = job_id or uuid.uuid4().hex
    now = time.time()
    conn.add(ExecJob(id=job_id, project_id=project_id, spec=json.dumps(spec),
                     state="queued", flow_id=flow_id, created_at=now,
                     updated_at=now))
    await conn.flush()
    return job_id


async def get(conn, job_id: str) -> dict | None:
    return _decode(as_row(await conn.execute(
        select_rows(ExecJob).where(ExecJob.id == job_id))))


async def spec(conn, job_id: str) -> dict:
    value = (await conn.execute(
        select(ExecJob.spec).where(ExecJob.id == job_id))).scalar_one_or_none()
    try:
        return json.loads(value or "{}")
    except ValueError:
        return {}


async def state(conn, job_id: str) -> str:
    found = (await conn.execute(
        select(ExecJob.state).where(ExecJob.id == job_id))).scalar_one_or_none()
    return str(found) if found else "missing"


async def set_state(conn, job_id: str, state: str, error: str = "") -> None:
    await conn.execute(sql_update(ExecJob).where(ExecJob.id == job_id).values(
        state=state, error=error[:2000], updated_at=time.time()))


async def save_spec(conn, job_id: str, spec: dict) -> None:
    await conn.execute(sql_update(ExecJob).where(ExecJob.id == job_id).values(
        spec=json.dumps(spec), updated_at=time.time()))


async def cancel(conn, job_id: str, error: str = "") -> None:
    values: dict = {"state": "canceled", "updated_at": time.time()}
    if error:
        values["error"] = error[:2000]
    await conn.execute(sql_update(ExecJob).where(ExecJob.id == job_id)
                       .values(**values))


async def list_jobs(conn, project_id: str, limit: int = 200) -> list[dict]:
    result = await conn.execute(
        select_rows(ExecJob).where(ExecJob.project_id == project_id)
        .order_by(ExecJob.created_at.desc()).limit(max(1, min(limit, 500))))
    return [_decode(item) for item in as_rows(result)]


async def latest(conn, project_id: str) -> dict | None:
    found = await list_jobs(conn, project_id, limit=1)
    return found[0] if found else None


async def active(conn, project_id: str) -> dict | None:
    """The queued or running job a project already has, if any."""
    found = as_row(await conn.execute(
        select_rows(ExecJob)
        .where(ExecJob.project_id == project_id, ExecJob.state.in_(ACTIVE))
        .order_by(ExecJob.created_at.desc()).limit(1)))
    return _decode(found)