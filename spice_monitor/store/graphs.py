# SPDX-License-Identifier: AGPL-3.0-or-later

"""Storage for run DAG documents and their executions.

A graph run keeps a snapshot of the document it started with, so editing the
graph later cannot change what a half-finished run is doing and two runs of
the same version replay the same nodes.
"""
from __future__ import annotations

import json
import time
import uuid

from sqlalchemy import delete as sql_delete
from sqlalchemy import select, update as sql_update

from .db import row, rows, select_rows
from .models import GraphNodeRun, GraphRun, RunGraph

DEFAULT_DOC = {"nodes": [], "edges": []}


def _graph(item: dict | None) -> dict | None:
    if item is None:
        return None
    try:
        item["doc"] = json.loads(item.get("doc") or "{}")
    except ValueError:
        item["doc"] = dict(DEFAULT_DOC)
    return item


async def list_graphs(conn, project_id: str) -> list[dict]:
    result = await conn.execute(
        select_rows(RunGraph).where(RunGraph.project_id == project_id)
        .order_by(RunGraph.updated_at.desc()))
    return [_graph(item) for item in rows(result)]


async def get(conn, graph_id: str) -> dict | None:
    return _graph(row(await conn.execute(
        select_rows(RunGraph).where(RunGraph.id == graph_id))))


async def create(conn, project_id: str, name: str, doc: dict,
                 created_by: str | None = None) -> str:
    graph_id = uuid.uuid4().hex
    now = time.time()
    conn.add(RunGraph(id=graph_id, project_id=project_id, name=name,
                      doc=json.dumps(doc), version=1, created_by=created_by,
                      created_at=now, updated_at=now))
    await conn.commit()
    return graph_id


async def update(conn, graph_id: str, name: str | None, doc: dict | None) -> None:
    exists = (await conn.execute(
        select(RunGraph.id).where(RunGraph.id == graph_id))).first()
    if exists is None:
        raise KeyError(graph_id)
    values: dict = {"updated_at": time.time()}
    if name is not None:
        values["name"] = name
    if doc is not None:
        values["doc"] = json.dumps(doc)
        values["version"] = RunGraph.version + 1
    await conn.execute(
        sql_update(RunGraph).where(RunGraph.id == graph_id).values(**values))
    await conn.commit()


async def delete(conn, graph_id: str) -> None:
    await conn.execute(sql_delete(RunGraph).where(RunGraph.id == graph_id))
    await conn.commit()


async def create_run(conn, graph: dict, trigger: str = "manual",
                     ctx: dict | None = None) -> str:
    run_id = uuid.uuid4().hex
    conn.add(GraphRun(id=run_id, graph_id=graph["id"],
                      project_id=graph["project_id"], trigger=trigger,
                      ctx=json.dumps(ctx or {}), doc=json.dumps(graph["doc"]),
                      status="running", version=graph["version"],
                      started_at=time.time()))
    await conn.commit()
    return run_id


async def list_runs(conn, project_id: str, limit: int = 100) -> list[dict]:
    result = await conn.execute(
        select_rows(GraphRun).where(GraphRun.project_id == project_id)
        .order_by(GraphRun.started_at.desc()).limit(limit))
    return rows(result)


async def get_run(conn, run_id: str) -> dict | None:
    out = row(await conn.execute(
        select_rows(GraphRun).where(GraphRun.id == run_id)))
    if out is None:
        return None
    for field in ("ctx", "doc"):
        try:
            out[field] = json.loads(out.get(field) or "{}")
        except ValueError:
            out[field] = {}
    nodes = rows(await conn.execute(
        select_rows(GraphNodeRun).where(GraphNodeRun.graph_run_id == run_id)
        .order_by(GraphNodeRun.started_at, GraphNodeRun.node_id)))
    for node in nodes:
        try:
            node["output"] = json.loads(node.get("output") or "{}")
        except ValueError:
            node["output"] = {}
    out["nodes"] = nodes
    return out


async def cancel(conn, run_id: str) -> bool:
    status = (await conn.execute(
        select(GraphRun.status).where(GraphRun.id == run_id))).scalar_one_or_none()
    if status is None or status in ("succeeded", "failed", "canceled"):
        return False
    await conn.execute(
        sql_update(GraphRun).where(GraphRun.id == run_id)
        .values(status="canceled"))
    await conn.commit()
    return True

async def resume(conn, run_id: str) -> None:
    """Put a failed or canceled run back into `running` so it can restart."""
    await conn.execute(
        sql_update(GraphRun).where(GraphRun.id == run_id)
        .values(status="running", ended_at=None, error=""))
