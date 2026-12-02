# SPDX-License-Identifier: AGPL-3.0-or-later

"""Run DAGs, their runs and actions."""
from __future__ import annotations
import asyncio
import time
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...exec.graph import nodes as graph_nodes
from ...exec.graph.runtime import GraphRunner
from ...store import graphs as graphs_store
from ...store.models import ExecJob, GraphNodeRun, GraphRun
from .schemas import ActionIn
from .access import _project, db, principal
from .jobs import _track_task

router = APIRouter()

# ------------------------------------------------------------------ graphs
class GraphIn(BaseModel):
    name: str = "Run graph"
    doc: dict = Field(default_factory=lambda: {"nodes": [], "edges": []})


class GraphRunIn(BaseModel):
    ctx: dict = Field(default_factory=dict)
    trigger: str = "manual"


async def _graph(conn, who, pid: str, graph_id: str) -> dict:
    await _project(conn, who, pid)
    graph = await graphs_store.get(conn, graph_id)
    if graph is None or graph["project_id"] != pid:
        raise HTTPException(404, "graph not found")
    return graph



async def _start_graph(request: Request, graph_run_id: str) -> None:
    runner = GraphRunner(request.app.state.db_path, graph_run_id,
                         poll_seconds=int(request.app.state.poll_seconds),
                         logger=lambda message: None)
    _track_task(request.app, graph_run_id, runner)


@router.get("/graphs/nodes")
async def graph_catalog(who: rbac.Principal = Depends(principal)):
    return {"nodes": graph_nodes.catalog()}


@router.get("/projects/{pid}/graphs")
async def list_graphs(pid: str, who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"graphs": [{key: value for key, value in graph.items()
                        if key != "doc"}
                       for graph in await graphs_store.list_graphs(conn, pid)]}


@router.post("/projects/{pid}/graphs", status_code=201)
async def create_graph(pid: str, body: GraphIn,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    problems = graph_nodes.validate(body.doc)
    if problems:
        raise HTTPException(400, "; ".join(problems))
    graph_id = await graphs_store.create(conn, pid, body.name, body.doc,
                                         getattr(who, "user_id", None))
    return {"id": graph_id}


@router.get("/projects/{pid}/graphs/{graph_id}")
async def get_graph(pid: str, graph_id: str,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    graph = await _graph(conn, who, pid, graph_id)
    return {"graph": graph, "problems": graph_nodes.validate(graph["doc"])}


@router.put("/projects/{pid}/graphs/{graph_id}")
async def put_graph(pid: str, graph_id: str, body: GraphIn,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    await _graph(conn, who, pid, graph_id)
    problems = graph_nodes.validate(body.doc)
    if problems:
        raise HTTPException(400, "; ".join(problems))
    await graphs_store.update(conn, graph_id, body.name, body.doc)
    return {"ok": True}


@router.delete("/projects/{pid}/graphs/{graph_id}")
async def delete_graph(pid: str, graph_id: str,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    await _graph(conn, who, pid, graph_id)
    await graphs_store.delete(conn, graph_id)
    return {"ok": True}


@router.post("/projects/{pid}/graphs/{graph_id}/run", status_code=201)
async def run_graph_now(pid: str, graph_id: str, body: GraphRunIn,
                        request: Request,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "exec")
    graph = await _graph(conn, who, pid, graph_id)
    problems = graph_nodes.validate(graph["doc"])
    if problems:
        raise HTTPException(400, "; ".join(problems))
    # One running execution per graph: two would drive the same adapter and
    # state directory at once.
    busy = (await conn.execute(
        select(GraphRun.id).where(GraphRun.graph_id == graph_id,
                                  GraphRun.status == "running")
    )).scalar_one_or_none()
    if busy:
        raise HTTPException(409, f"graph is already running as {busy}")
    run_id = await graphs_store.create_run(conn, graph, body.trigger, body.ctx)
    await conn.commit()
    try:
        await _start_graph(request, run_id)
    except Exception as exc:  # noqa: BLE001
        await conn.execute(sql_update(GraphRun)
                           .where(GraphRun.id == run_id)
                           .values(status="failed", error=str(exc)[:2000],
                                   ended_at=time.time()))
        await conn.commit()
        raise HTTPException(400, f"cannot start graph: {exc}") from exc
    return {"id": run_id}


@router.get("/projects/{pid}/graph-runs")
async def list_graph_runs(pid: str, who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"runs": await graphs_store.list_runs(conn, pid)}


@router.get("/graph-runs/{run_id}")
async def get_graph_run(run_id: str, who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    run = await graphs_store.get_run(conn, run_id)
    if run is None:
        raise HTTPException(404, "graph run not found")
    await _project(conn, who, run["project_id"])
    return {"run": run}


@router.post("/graph-runs/{run_id}/actions")
async def graph_run_action(run_id: str, body: ActionIn, request: Request,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    run = await graphs_store.get_run(conn, run_id)
    if run is None:
        raise HTTPException(404, "graph run not found")
    project = await _project(conn, who, run["project_id"], "exec")
    if body.action == "cancel":
        await graphs_store.cancel(conn, run_id)
        # Stop the session the graph is blocked on, if any. The graph runner
        # then sees the canceled status at its next check.
        job_ids = (await conn.execute(
            select(GraphNodeRun.job_id).where(
                GraphNodeRun.graph_run_id == run_id,
                GraphNodeRun.state == "running",
                GraphNodeRun.job_id.is_not(None)))).scalars().all()
        if job_ids:
            try:
                from ...adapters import registry
                adapter = registry.build(
                    project["config"].get("adapter", "none"),
                    project["config"].get("exec") or {})
                await asyncio.to_thread(adapter.cancel)
            except Exception:  # noqa: BLE001 - the status change still counts
                pass
            await conn.execute(
                sql_update(ExecJob)
                .where(ExecJob.id.in_(job_ids), ExecJob.state == "running")
                .values(state="canceled", updated_at=time.time()))
            await conn.commit()
        return {"ok": True}
    if body.action != "resume":
        raise HTTPException(400, "only cancel and resume are supported")
    if run["status"] not in ("failed", "canceled"):
        raise HTTPException(409, f"graph run is {run['status']}, not resumable")
    await conn.execute(sql_update(GraphRun).where(GraphRun.id == run_id)
                       .values(status="running", ended_at=None, error=""))
    await conn.commit()
    await _start_graph(request, run_id)
    return {"ok": True}
