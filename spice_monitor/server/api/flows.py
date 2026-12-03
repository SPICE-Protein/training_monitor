# SPDX-License-Identifier: AGPL-3.0-or-later

"""Flows and flow runs."""
from __future__ import annotations
import json
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...exec.flow import nodes as flow_nodes
from ...exec.flow.runtime import FlowError, run_graph
from ...store import flows as flows_store
from .schemas import DryRunIn, FlowIn
from .access import _project, db, principal

router = APIRouter()

# ------------------------------------------------------------------- flows
@router.get("/flows/nodes")
async def flow_catalog(who: rbac.Principal = Depends(principal)):
    return {"nodes": flow_nodes.catalog(), "triggers": flow_nodes.TRIGGERS,
            "actions": flow_nodes.ACTIONS}


async def _flow(conn, who, pid: str, flow_id: str) -> dict:
    await _project(conn, who, pid)
    flow = await flows_store.get(conn, pid, flow_id)
    if flow is None:
        raise HTTPException(404, "flow not found")
    return flow


@router.get("/projects/{pid}/flows")
async def list_flows(pid: str, who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"flows": await flows_store.list_flows(conn, pid)}


@router.post("/projects/{pid}/flows", status_code=201)
async def create_flow(pid: str, body: FlowIn,
                      who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    problems = flow_nodes.validate(body.doc)
    if problems:
        raise HTTPException(400, "; ".join(problems))
    flow_id = await flows_store.create(conn, pid, body.name, body.doc)
    await conn.commit()
    return {"id": flow_id}


@router.get("/projects/{pid}/flows/{flow_id}")
async def get_flow(pid: str, flow_id: str,
                   who: rbac.Principal = Depends(principal),
                   conn: AsyncSession = Depends(db)):
    flow = await _flow(conn, who, pid, flow_id)
    return {"flow": flow, "problems": flow_nodes.validate(flow["doc"])}


@router.put("/projects/{pid}/flows/{flow_id}")
async def put_flow(pid: str, flow_id: str, body: FlowIn,
                   who: rbac.Principal = Depends(principal),
                   conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    await _flow(conn, who, pid, flow_id)
    problems = flow_nodes.validate(body.doc)
    if problems:
        raise HTTPException(400, "; ".join(problems))
    await flows_store.update(conn, flow_id, body.name, body.doc)
    await conn.commit()
    return {"ok": True}


@router.delete("/projects/{pid}/flows/{flow_id}")
async def delete_flow(pid: str, flow_id: str,
                      who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    await flows_store.delete(conn, pid, flow_id)
    await conn.commit()
    return {"ok": True}


@router.post("/projects/{pid}/flows/{flow_id}/dry-run")
async def dry_run(pid: str, flow_id: str, body: DryRunIn,
                  who: rbac.Principal = Depends(principal),
                  conn: AsyncSession = Depends(db)):
    flow = await _flow(conn, who, pid, flow_id)
    ctx = dict(body.ctx)
    # Saved flows and old clients use the SPICE-era names; the editor and the
    # generic executor use the neutral ones.
    if "next_step" not in ctx and "next_ep" in ctx:
        ctx["next_step"] = ctx["next_ep"]
    if "max_steps" not in ctx and "max_episodes" in ctx:
        ctx["max_steps"] = ctx["max_episodes"]
    if "target" not in ctx and "tag" in ctx:
        ctx["target"] = ctx["tag"]
    trigger = next((n.get("data", {}).get("event")
                    for n in flow["doc"].get("nodes", [])
                    if n.get("type") == "trigger"), "")
    ctx.setdefault("event", trigger)
    try:
        return {"decision": run_graph(flow["doc"], ctx)}
    except FlowError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/projects/{pid}/flow-runs")
async def list_flow_runs(pid: str, who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"runs": await flows_store.list_runs(conn, pid)}


async def _flow_run(conn, who: rbac.Principal, run_id: str) -> dict:
    run = await flows_store.get_run(conn, run_id)
    if run is None:
        raise HTTPException(404, "flow run not found")
    await _project(conn, who, run["project_id"])
    return run


@router.get("/flow-runs/{run_id}")
async def get_flow_run(run_id: str, who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    return await _flow_run(conn, who, run_id)


@router.post("/flow-runs/{run_id}/replay")
async def replay_flow_run(run_id: str, who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    """Run the recorded context through the current document and compare.

    The trace is the record of what the executor decided; replaying it shows
    whether a later edit to the flow would decide the same thing.
    """
    run = await _flow_run(conn, who, run_id)
    doc = await flows_store.doc(conn, run["flow_id"])
    if doc is None:
        raise HTTPException(404, "flow not found")
    try:
        replayed = run_graph(doc, dict(run["ctx"]))
    except (ValueError, FlowError) as exc:
        raise HTTPException(400, str(exc)) from exc
    match = json.dumps(replayed, sort_keys=True) == json.dumps(
        run["result"], sort_keys=True)
    return {"match": match, "recorded": run["result"], "replay": replayed,
            "trace": replayed.get("trace", [])}
