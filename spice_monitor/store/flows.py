# SPDX-License-Identifier: AGPL-3.0-or-later

"""Flow documents and the record of what each execution decided."""
from __future__ import annotations

import json
import time
import uuid

from sqlalchemy import delete as sql_delete
from sqlalchemy import select, update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import row as as_row, rows as as_rows, select_rows
from .models import Flow, FlowRun


def _flow(item: dict | None) -> dict | None:
    if item is None:
        return None
    try:
        item["doc"] = json.loads(item.get("doc") or "{}")
    except ValueError:
        item["doc"] = {}
    return item


async def get(conn, project_id: str, flow_id: str) -> dict | None:
    return _flow(as_row(await conn.execute(
        select_rows(Flow).where(Flow.id == flow_id,
                                Flow.project_id == project_id))))


async def list_flows(conn, project_id: str) -> list[dict]:
    result = await conn.execute(
        select(Flow.id, Flow.name, Flow.version, Flow.updated_at)
        .where(Flow.project_id == project_id)
        .order_by(Flow.updated_at.desc()))
    return as_rows(result)


def _text(doc) -> str:
    """A document arrives as a dict from the editor and as JSON text from the
    shipped defaults, so store it as text either way."""
    return doc if isinstance(doc, str) else json.dumps(doc)


async def create(conn, project_id: str, name: str, doc) -> str:
    flow_id = uuid.uuid4().hex
    await conn.execute(sqlite_insert(Flow).values(
        id=flow_id, project_id=project_id, name=name, doc=_text(doc),
        version=1, updated_at=time.time()))
    return flow_id


async def update(conn, flow_id: str, name: str, doc) -> None:
    await conn.execute(sql_update(Flow).where(Flow.id == flow_id).values(
        name=name, doc=_text(doc), version=Flow.version + 1,
        updated_at=time.time()))


async def delete(conn, project_id: str, flow_id: str) -> None:
    await conn.execute(sql_delete(Flow).where(
        Flow.id == flow_id, Flow.project_id == project_id))


async def doc(conn, flow_id: str) -> dict | None:
    raw = (await conn.execute(
        select(Flow.doc).where(Flow.id == flow_id))).scalar_one_or_none()
    if raw is None:
        return None
    try:
        return json.loads(raw or "{}")
    except ValueError:
        return None


# ----------------------------------------------------------------- flow runs
def _flow_run(item: dict | None) -> dict | None:
    if item is None:
        return None
    for name in ("ctx", "result"):
        try:
            item[name] = json.loads(item.get(name) or "{}")
        except ValueError:
            item[name] = {}
    return item


async def get_run(conn, run_id: str) -> dict | None:
    return _flow_run(as_row(await conn.execute(
        select_rows(FlowRun).where(FlowRun.id == run_id))))


async def list_runs(conn, project_id: str, limit: int = 100) -> list[dict]:
    result = await conn.execute(
        select_rows(FlowRun).where(FlowRun.project_id == project_id)
        .order_by(FlowRun.started_at.desc()).limit(limit))
    return as_rows(result)


async def create_run(conn, flow_id: str, project_id: str, trigger: str,
                     ctx: dict, result: dict, status: str,
                     started_at: float, ended_at: float | None = None,
                     error: str = "") -> str:
    run_id = uuid.uuid4().hex
    await conn.execute(sqlite_insert(FlowRun).values(
        id=run_id, flow_id=flow_id, project_id=project_id, trigger=trigger,
        ctx=json.dumps(ctx), result=json.dumps(result), status=status,
        started_at=started_at, ended_at=ended_at, error=error))
    return run_id