# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import time

import pytest

from spice_monitor.exec.graph import nodes as graph_nodes
from spice_monitor.exec.graph.runtime import GraphRunner
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from spice_monitor.store import graphs as graphs_store
from spice_monitor.store import metrics as metrics_store
from spice_monitor.store import runs as runs_store
from spice_monitor.store.db import connect, init, init_sync
from spice_monitor.store.models import ExecJob, GraphNodeRun, Org, Project

from sync_store import add, count


async def _db(tmp_path):
    path = str(tmp_path / "m.db")
    await init(path)
    async with connect(path) as conn:
        await conn.execute(sqlite_insert(Org).values(
            id="o", slug="lab", name="Lab", created_at=time.time()))
        await conn.execute(sqlite_insert(Project).values(
            id="p", org_id="o", slug="exp", name="Exp",
            config=json.dumps({"source": {"build_dir": ""}}),
            created_at=time.time()))
        await conn.commit()
    return path


async def _start(path, doc, ctx=None):
    async with connect(path) as conn:
        graph_id = await graphs_store.create(conn, "p", "graph", doc)
        graph = await graphs_store.get(conn, graph_id)
        run_id = await graphs_store.create_run(conn, graph, "manual", ctx or {})
        await conn.commit()
        return run_id


async def _run(path, doc, ctx=None):
    run_id = await _start(path, doc, ctx)
    await GraphRunner(path, run_id).run()
    async with connect(path) as conn:
        return await graphs_store.get_run(conn, run_id)


def _node(node_id, node_type, **data):
    return {"id": node_id, "type": node_type, "data": data}


def _edge(edge_id, source, target, port="out"):
    return {"id": edge_id, "source": source, "sourceHandle": port,
            "target": target}


def _branching_doc(retries=0):
    """run -> eval -> condition -> (yes | no) merges, both ending in a merge."""
    return {"nodes": [
        _node("make", "run", run_key="1hyq", name="1hyq"),
        _node("score", "eval", run_key="1hyq", expr="ctx.loss < 0.5",
              retries=retries),
        _node("check", "condition", expr="ctx.passed"),
        _node("good", "merge"),
        _node("bad", "merge"),
    ], "edges": [
        _edge("e1", "make", "score"),
        _edge("e2", "score", "check"),
        _edge("e3", "check", "good", "true"),
        _edge("e4", "check", "bad", "false"),
    ]}


def test_a_clean_document_passes_validation():
    assert graph_nodes.validate(_branching_doc()) == []


def test_validation_rejects_cycles_and_unknown_types():
    cycle = {"nodes": [_node("a", "run", run_key="x"),
                       _node("b", "merge")],
             "edges": [_edge("e1", "a", "b"), _edge("e2", "b", "a")]}
    assert any("cycle" in problem for problem in graph_nodes.validate(cycle))

    unknown = {"nodes": [_node("a", "script")], "edges": []}
    assert any("unknown node type" in problem
               for problem in graph_nodes.validate(unknown))


def test_validation_rejects_a_condition_that_leads_nowhere():
    doc = {"nodes": [_node("a", "run", run_key="x"),
                     _node("check", "condition", expr="ctx.passed")],
           "edges": [_edge("e1", "a", "check")]}
    problems = graph_nodes.validate(doc)
    assert any("no outgoing edge" in problem for problem in problems)


def test_one_sided_condition_is_allowed():
    doc = {"nodes": [_node("a", "run", run_key="x"),
                     _node("check", "condition", expr="ctx.passed"),
                     _node("done", "merge")],
           "edges": [_edge("e1", "a", "check"),
                     _edge("e2", "check", "done", "true")]}
    assert graph_nodes.validate(doc) == []


async def test_true_branch_runs_and_the_other_branch_is_skipped(tmp_path):
    path = await _db(tmp_path)
    async with connect(path) as conn:
        run_id = await runs_store.upsert(conn, "p", "1hyq", name="1hyq")
        await metrics_store.log_points(conn, run_id,
                                       [("loss", 1.0, 0, 0.1, time.time())])
        await conn.commit()

    run = await _run(path, _branching_doc())
    states = {node["node_id"]: node["state"] for node in run["nodes"]}
    assert run["status"] == "succeeded"
    assert states == {"make": "succeeded", "score": "succeeded",
                      "check": "succeeded", "good": "succeeded",
                      "bad": "skipped"}
    assert run["ctx"]["metrics"]["loss"] == pytest.approx(0.1)


async def test_a_failing_node_skips_its_downstream_and_fails_the_graph(tmp_path):
    path = await _db(tmp_path)
    run = await _run(path, _branching_doc())
    states = {node["node_id"]: node["state"] for node in run["nodes"]}
    assert run["status"] == "failed"
    assert states["score"] == "failed"
    assert states["check"] == "skipped"
    score = next(node for node in run["nodes"] if node["node_id"] == "score")
    assert score["error"]


async def test_retries_run_before_the_node_fails(tmp_path):
    path = await _db(tmp_path)
    run = await _run(path, _branching_doc(retries=2))
    score = next(node for node in run["nodes"] if node["node_id"] == "score")
    assert score["attempt"] == 3 and score["state"] == "failed"


async def test_resuming_terminal_nodes_does_not_repeat_them(tmp_path):
    path = await _db(tmp_path)
    run_id = await _start(path, _branching_doc())
    await GraphRunner(path, run_id).run()
    async with connect(path) as conn:
        first = await graphs_store.get_run(conn, run_id)
    await GraphRunner(path, run_id).run()
    async with connect(path) as conn:
        second = await graphs_store.get_run(conn, run_id)
    assert [n["job_id"] for n in first["nodes"]] == \
        [n["job_id"] for n in second["nodes"]]
    assert {n["node_id"]: n["attempt"] for n in first["nodes"]} == \
        {n["node_id"]: n["attempt"] for n in second["nodes"]}
    assert second["status"] == "succeeded"


async def test_a_canceled_graph_marks_pending_nodes_canceled(tmp_path):
    path = await _db(tmp_path)
    run_id = await _start(path, _branching_doc())
    async with connect(path) as conn:
        await graphs_store.cancel(conn, run_id)
    await GraphRunner(path, run_id).run()
    async with connect(path) as conn:
        run = await graphs_store.get_run(conn, run_id)
    assert run["status"] == "canceled"
    assert all(node["state"] == "canceled" for node in run["nodes"])


async def test_a_session_with_an_orphaned_job_fails_instead_of_resubmitting(tmp_path):
    path = await _db(tmp_path)
    doc = {"nodes": [_node("train", "session", queue="1hyq")], "edges": []}
    run_id = await _start(path, doc)
    async with connect(path) as conn:
        await conn.execute(sqlite_insert(ExecJob).values(
            id="j1", project_id="p", spec="{}", state="running",
            created_at=time.time(), updated_at=time.time()))
        await conn.execute(sqlite_insert(GraphNodeRun).values(
            graph_run_id=run_id, node_id="train", state="running",
            attempt=1, job_id="j1"))
        await conn.commit()

    await GraphRunner(path, run_id).run()
    async with connect(path) as conn:
        run = await graphs_store.get_run(conn, run_id)
    assert run["status"] == "failed"
    assert "refusing to start a second session" in run["nodes"][0]["error"]
    assert count(path, ExecJob) == 1


async def test_condition_false_port_activates_the_other_branch(tmp_path):
    path = await _db(tmp_path)
    async with connect(path) as conn:
        run_id = await runs_store.upsert(conn, "p", "1hyq")
        await metrics_store.log_points(conn, run_id,
                                       [("loss", 1.0, 0, 0.9, time.time())])
        await conn.commit()
    run = await _run(path, _branching_doc())
    states = {node["node_id"]: node["state"] for node in run["nodes"]}
    assert states["bad"] == "succeeded" and states["good"] == "skipped"

def test_the_cli_runs_a_graph_in_the_foreground(tmp_path, capsys):
    from spice_monitor import cli

    path = str(tmp_path / "m.db")
    init_sync(path)
    add(path, Org, id="o", slug="lab", name="Lab", created_at=time.time())
    add(path, Project, id="p", org_id="o", slug="exp", name="Exp",
        config=json.dumps({"source": {"build_dir": ""}}),
        created_at=time.time())
    doc = json.dumps({"nodes": [_node("make", "run", run_key="1hyq")],
                      "edges": []})
    rc = cli.main(["--db", path, "graph", "run", "--project", "exp",
                   "--doc", doc])
    out = capsys.readouterr().out
    assert rc == 0
    assert "succeeded" in out and "make" in out
