# SPDX-License-Identifier: AGPL-3.0-or-later

"""Execute a run DAG.

The runtime walks the graph once, in dependency order, and records every
transition in `graph_node_runs`. One node runs at a time: a graph usually
drives one adapter and one state directory, so parallel branches would race
on the same machine. Order is still decided by the edges, and independent
branches run in document order.

State rules:

    pending -> running -> succeeded | failed
    pending -> skipped      when every route into it died on another branch
    pending -> canceled     when the graph is canceled

A condition activates only the port it chose; the other port's edges are
dead. A failed node kills its outgoing edges, and a node whose every incoming
edge is dead is skipped, so a failure never leaves half a branch waiting.

Cancellation is cooperative: the running node finishes, then the remaining
pending nodes are canceled. A session node cannot be interrupted mid-session
because the executor owns that adapter call.

Resuming reruns `run()` on the same graph run. Terminal nodes stay terminal.
A node left in `running` by a crash is retried, except a session node whose
job is still non-terminal: that job has lost its task, so the node fails
with a reason rather than submitting a second training session.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid

from sqlalchemy import select, update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ...adapters import registry
from ...store import jobs as jobs_store
from ...store import metrics as metrics_store
from ...store import runs as runs_store
from ...store.db import connect
from ...store.models import GraphNodeRun, GraphRun, Project
from .. import placement
from ..executor import JobRunner, load_flows
from ..flow.expr import evaluate_bool
from ..state_store import (KaggleStateStore, LocalStateStore, find_session_root,
                           merge_harvest)
from .nodes import DEFAULT_PORT, validate

TERMINAL_NODE = {"succeeded", "failed", "skipped", "canceled"}
SAVE_CTX_FIELDS = {"nodes", "metrics", "harvest"}


class GraphError(ValueError):
    pass


def _edge_key(edge: dict) -> tuple[str, str, str]:
    return (edge.get("source"), edge.get("sourceHandle") or DEFAULT_PORT,
            edge.get("target"))


class GraphRunner:
    """Runs one `graph_runs` row to completion. Await `run()`."""

    def __init__(self, db_path: str, graph_run_id: str, poll_seconds: int = 5,
                 logger=print):
        self.db_path = db_path
        self.graph_run_id = graph_run_id
        self.poll_seconds = poll_seconds
        self.log = logger

    # ------------------------------------------------------------- plumbing
    async def _finish(self, status: str, error: str = "") -> None:
        async with connect(self.db_path) as conn:
            await conn.execute(sql_update(GraphRun).where(
                GraphRun.id == self.graph_run_id).values(
                status=status, ended_at=time.time(), error=error[:2000]))
            await conn.commit()

    async def _save_ctx(self, ctx: dict) -> None:
        async with connect(self.db_path) as conn:
            await conn.execute(sql_update(GraphRun).where(
                GraphRun.id == self.graph_run_id).values(ctx=json.dumps(ctx)))
            await conn.commit()

    async def _canceled(self) -> bool:
        async with connect(self.db_path) as conn:
            status = (await conn.execute(
                select(GraphRun.status).where(
                    GraphRun.id == self.graph_run_id))).scalar_one_or_none()
        return status == "canceled"

    async def _node_row(self, node_id: str) -> dict:
        async with connect(self.db_path) as conn:
            found = (await conn.execute(
                select(GraphNodeRun.__table__).where(
                    GraphNodeRun.graph_run_id == self.graph_run_id,
                    GraphNodeRun.node_id == node_id))).first()
        return dict(found._mapping) if found else {}

    async def _set_node(self, node_id: str, **fields) -> None:
        allowed = {"state", "attempt", "run_id", "session_id", "job_id",
                   "output", "started_at", "ended_at", "error"}
        values: dict = {}
        for name, value in fields.items():
            if name not in allowed:
                raise GraphError(f"unknown node field {name!r}")
            values[name] = json.dumps(value) if name == "output" else value
        async with connect(self.db_path) as conn:
            await conn.execute(sqlite_insert(GraphNodeRun).values(
                graph_run_id=self.graph_run_id, node_id=node_id
            ).on_conflict_do_nothing())
            if values:
                await conn.execute(sql_update(GraphNodeRun).where(
                    GraphNodeRun.graph_run_id == self.graph_run_id,
                    GraphNodeRun.node_id == node_id).values(**values))
            await conn.commit()

    # ---------------------------------------------------------------- run
    async def run(self) -> None:
        async with connect(self.db_path) as conn:
            found = (await conn.execute(
                select(GraphRun.__table__).where(
                    GraphRun.id == self.graph_run_id))).first()
            if found is None:
                raise GraphError(
                    f"graph run {self.graph_run_id} does not exist")
            row = dict(found._mapping)
            project = (await conn.execute(
                select(Project.__table__).where(
                    Project.id == row["project_id"]))).first()
        if project is None:
            await self._finish("failed", "project no longer exists")
            return
        self.project = dict(project._mapping)
        try:
            self.project["config"] = json.loads(self.project["config"] or "{}")
        except ValueError:
            self.project["config"] = {}
        try:
            self.doc = json.loads(row["doc"] or "{}")
            self.ctx = json.loads(row["ctx"] or "{}")
        except ValueError:
            await self._finish("failed", "graph document is not valid JSON")
            return
        problems = validate(self.doc)
        if problems:
            await self._finish("failed", "; ".join(problems))
            return
        self.ctx.setdefault("nodes", {})
        try:
            await self._loop()
        except Exception as exc:  # noqa: BLE001 - surface the reason in the row
            await self._finish("failed", str(exc))
            self.log(f"graph {self.graph_run_id} failed: {exc}")

    async def _loop(self) -> None:
        nodes = {node["id"]: node for node in self.doc["nodes"]}
        incoming: dict[str, list[dict]] = {}
        outgoing: dict[str, list[dict]] = {}
        for edge in self.doc["edges"]:
            incoming.setdefault(edge.get("target"), []).append(edge)
            outgoing.setdefault(edge.get("source"), []).append(edge)
        activated: set[tuple[str, str, str]] = set()
        states = {}
        for node_id in nodes:
            state = (await self._node_row(node_id)).get("state") or "pending"
            if state == "running":
                # The task that owned this node is gone; run it again.
                state = "pending"
                await self._set_node(node_id, state="pending")
            states[node_id] = state

        while True:
            if await self._canceled():
                for node_id, state in states.items():
                    if state == "pending":
                        states[node_id] = "canceled"
                        await self._set_node(node_id, state="canceled")
                await self._finish("canceled")
                return
            pending = [node_id for node_id, state in states.items()
                       if state == "pending"]
            if not pending:
                break
            ready, blocked = [], []
            for node_id in pending:
                edges = incoming.get(node_id, [])
                if any(states.get(edge.get("source"), "pending")
                       not in TERMINAL_NODE for edge in edges):
                    continue
                if not edges:
                    ready.append(node_id)
                elif any(_edge_key(edge) in activated for edge in edges):
                    ready.append(node_id)
                else:
                    blocked.append(node_id)
            for node_id in blocked:
                states[node_id] = "skipped"
                await self._set_node(node_id, state="skipped",
                                     ended_at=time.time())
            if blocked:
                continue
            if not ready:
                await self._finish(
                    "failed",
                    "no runnable node left but the graph is not finished")
                return
            node_id = ready[0]
            node = nodes[node_id]
            if node.get("type") == "note":
                states[node_id] = "succeeded"
                await self._set_node(node_id, state="succeeded", output={},
                                     ended_at=time.time())
                continue
            ok, port = await self._execute_node(node)
            states[node_id] = "succeeded" if ok else "failed"
            for edge in outgoing.get(node_id, []):
                key = _edge_key(edge)
                if ok and (node.get("type") != "condition" or key[1] == port):
                    activated.add(key)
            if not ok:
                for other, state in states.items():
                    if state == "pending":
                        states[other] = "skipped"
                        await self._set_node(other, state="skipped",
                                             ended_at=time.time())
                await self._finish("failed", f"node {node_id} failed")
                return
        await self._finish("succeeded")

    # -------------------------------------------------------------- nodes
    async def _execute_node(self, node: dict) -> tuple[bool, str]:
        node_id = node["id"]
        data = node.get("data") or {}
        retries = max(0, min(int(data.get("retries") or 0), 5))
        row = await self._node_row(node_id)
        output = json.loads(row.get("output") or "{}") if row else {}
        attempt = int(row.get("attempt") or 0)
        port = DEFAULT_PORT
        for _ in range(retries + 1):
            attempt += 1
            await self._set_node(node_id, state="running", attempt=attempt,
                                 started_at=time.time(), error="")
            try:
                output, port = await self._run_node(node, output)
            except Exception as exc:  # noqa: BLE001 - reported on the node
                await self._set_node(node_id, state="failed",
                                     ended_at=time.time(),
                                     error=str(exc)[:2000], output=output)
                self.log(f"graph node {node_id} attempt {attempt} "
                         f"failed: {exc}")
                if attempt > retries:
                    return False, port
                continue
            await self._set_node(
                node_id, state="succeeded", ended_at=time.time(),
                output=output,
                **({"run_id": output["run_id"]}
                   if output.get("run_id") else {}))
            await self._merge_ctx(node_id, output)
            return True, port
        return False, port

    async def _merge_ctx(self, node_id: str, output: dict) -> None:
        for key, value in output.items():
            if key in SAVE_CTX_FIELDS:
                continue
            self.ctx[key] = value
        self.ctx.setdefault("nodes", {})[node_id] = output
        if output.get("metrics"):
            self.ctx.setdefault("metrics", {}).update(output["metrics"])
        if output.get("harvest"):
            self.ctx["harvest"] = output["harvest"]
        await self._save_ctx(self.ctx)

    async def _run_node(self, node: dict, output: dict) -> tuple[dict, str]:
        node_type = node.get("type")
        data = node.get("data") or {}
        if node_type == "run":
            return await self._node_run(data), DEFAULT_PORT
        if node_type == "session":
            row = await self._node_row(node["id"])
            previous = dict(output)
            if row.get("job_id"):
                previous["job_id"] = row["job_id"]
            return await self._node_session(node, data, previous), DEFAULT_PORT
        if node_type == "eval":
            return await self._node_eval(data), DEFAULT_PORT
        if node_type == "harvest":
            return await self._node_harvest(data), DEFAULT_PORT
        if node_type == "condition":
            truth = bool(evaluate_bool(str(data.get("expr") or ""), self.ctx))
            return {"port": "true" if truth else "false"}, \
                ("true" if truth else "false")
        if node_type == "merge":
            return {}, DEFAULT_PORT
        raise GraphError(f"node type {node_type!r} has no executor")

    async def _node_run(self, data: dict) -> dict:
        key = str(data.get("run_key")).strip()
        config = data.get("config") or {}
        if isinstance(config, str):
            try:
                config = json.loads(config)
            except ValueError as exc:
                raise GraphError(f"run config is not JSON: {exc}") from exc
        async with connect(self.db_path) as conn:
            run_id = await runs_store.upsert(
                conn, self.project["id"], key,
                name=str(data.get("name") or key), config=config)
            await conn.commit()
        return {"run_id": run_id, "run_key": key, "key": key}

    async def _node_session(self, node: dict, data: dict,
                            previous: dict) -> dict:
        job_id = str(previous.get("job_id") or "")
        if job_id:
            state = await self._job_state(job_id)
            if state == "done":
                return {**previous, "state": state}
            if state in ("failed", "stopped", "canceled"):
                raise GraphError(f"job {job_id} ended as {state}")
            raise GraphError(
                f"job {job_id} is {state} but no task is attached; "
                "refusing to start a second session")
        queue = [part.strip() for part in str(data.get("queue") or "").split(",")
                 if part.strip()]
        if not queue:
            raise GraphError("session node needs at least one run key")
        spec: dict = {"queue": queue}
        for source, cast in (("max_episodes", int), ("max_hours", float),
                             ("fresh_state", bool)):
            value = data.get(source)
            if value not in (None, ""):
                spec[source] = cast(value)
        job_id = uuid.uuid4().hex
        async with connect(self.db_path) as conn:
            await jobs_store.create(conn, self.project["id"], spec,
                                    job_id=job_id)
            await conn.commit()
        # Record the id before the executor starts, so a resume finds the job
        # instead of submitting a second session.
        await self._set_node(node["id"], job_id=job_id,
                             output={"job_id": job_id, "state": "queued"})
        config = dict(self.project["config"])
        build = (config.get("source") or {}).get("build_dir") or ""
        state_dir = os.path.join(build, "state") if build else ""
        exec_cfg = config.get("exec") or {}
        declared = bool(config.get("placements"))
        chosen = placement.resolve(
            config, {"push", "status", "output"},
            float(spec.get("max_hours") or exec_cfg.get("max_hours") or 0),
            spec.get("budget"))
        if chosen is None and declared:
            raise GraphError("no placement can take this session")
        if chosen is not None:
            exec_cfg = chosen.get("exec") or {}
            config["adapter"] = chosen["adapter"]
            config["exec"] = exec_cfg
        adapter = registry.build(config.get("adapter", "none"), exec_cfg)
        if adapter.name == "kaggle":
            store = KaggleStateStore(
                adapter, state_dir,
                os.path.join(build, "state_pkg") if build else "")
        else:
            store = LocalStateStore(state_dir)
        async with connect(self.db_path) as conn:
            flows = await load_flows(conn, self.project["id"])
        runner = JobRunner(self.db_path, self.project["id"], job_id, adapter,
                           store, config, flows, logger=self.log,
                           project_label=self.project.get("slug")
                           or self.project["id"])
        await runner.run()
        state = await self._job_state(job_id)
        if state != "done":
            raise GraphError(f"job {job_id} ended as {state}")
        return {"job_id": job_id, "state": state, "queue": queue}

    async def _job_state(self, job_id: str) -> str:
        async with connect(self.db_path) as conn:
            return await jobs_store.state(conn, job_id)

    async def _node_eval(self, data: dict) -> dict:
        key = str(data.get("run_key")).strip()
        async with connect(self.db_path) as conn:
            run = await runs_store.by_key(conn, self.project["id"], key)
            if run is None:
                raise GraphError(f"run {key!r} does not exist yet")
            values = {name: value for name, (_, value)
                      in (await metrics_store.last_values(
                          conn, run["id"])).items()}
        output = {"run_key": key, "metrics": values}
        expression = str(data.get("expr") or "").strip()
        if expression:
            scope = {**self.ctx, **values}
            output["passed"] = bool(evaluate_bool(expression, scope))
        return output

    async def _node_harvest(self, data: dict) -> dict:
        path = str(data.get("path") or "").strip()
        if not path:
            raise GraphError("harvest node needs a path")
        build = (self.project["config"].get("source") or {}).get("build_dir") or ""
        if not build:
            raise GraphError(
                "project has no build_dir, so there is no state to merge into")
        state_dir = os.path.join(build, "state")
        root = await asyncio.to_thread(find_session_root, path) or path
        if not await asyncio.to_thread(os.path.isdir, root):
            raise GraphError(f"harvest path {path} does not exist")
        merged = await asyncio.to_thread(merge_harvest, root, state_dir)
        return {"harvest": merged, "merged": merged.get("merged", False),
                "next_episode": merged.get("next_episode", 0)}