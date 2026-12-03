# SPDX-License-Identifier: AGPL-3.0-or-later

import json

import pytest

from spice_monitor.exec.flow import lua_sandbox
from spice_monitor.exec.flow.defaults import failed_flow, harvest_flow
from spice_monitor.exec.flow.expr import EvalError, evaluate, evaluate_bool
from spice_monitor.exec.flow.nodes import validate
from spice_monitor.exec.flow.runtime import FlowError, run_graph


def _doc(flow: str) -> dict:
    return json.loads(flow)


def test_expressions_read_context_and_call_whitelisted_builtins():
    ctx = {"last_q": 0.83, "survivors": 0, "tags": ["a", "b"]}
    assert evaluate_bool("ctx.last_q > 0.8 and ctx.survivors == 0", ctx)
    assert evaluate("len(ctx.tags)", ctx) == 2
    assert evaluate("ctx['missing']", ctx) is None
    assert evaluate_bool("'a' in ctx.tags", ctx)


@pytest.mark.parametrize("expr", [
    "__import__('os')",
    "open('/etc/passwd')",
    "ctx.get('last_q')",
    "lambda: 1",
    "[x for x in ctx]",
    "ctx.last_q.__class__",
])
def test_expressions_reject_everything_else(expr):
    with pytest.raises(EvalError):
        evaluate(expr, {"last_q": 1.0})


def test_dunder_attribute_on_a_dict_is_just_a_missing_key():
    # ctx is a plain dict, so `__class__` names a key, not the type.
    assert evaluate("ctx.__class__", {}) is None


def test_default_flows_are_valid_documents():
    assert validate(_doc(harvest_flow())) == []
    assert validate(_doc(failed_flow())) == []


def test_validate_names_the_problem():
    doc = _doc(harvest_flow())
    doc["nodes"].append({"id": "trigger2", "type": "trigger",
                         "data": {"event": "harvest.done"}})
    problems = validate(doc)
    assert any("trigger" in p for p in problems)

    doc = _doc(harvest_flow())
    doc["edges"].append({"id": "e4", "source": "again", "target": "done",
                         "sourceHandle": "out"})
    assert any("cycle" in p for p in validate(doc))


def test_harvest_flow_matches_the_supervisor():
    flow = _doc(harvest_flow())
    keep = run_graph(flow, {"event": "harvest.done", "next_ep": 5,
                            "max_episodes": 20})
    assert keep["decision"] == "continue"
    move = run_graph(flow, {"event": "harvest.done", "next_ep": 20,
                            "max_episodes": 20})
    assert move["decision"] == "next_protein"


def test_next_target_sets_the_decision():
    # The generic name must reach the executor; a node that only lands in
    # `actions` leaves the decision empty and the executor continues.
    doc = {
        "nodes": [
            {"id": "t", "type": "trigger", "data": {"event": "manual"}},
            {"id": "a", "type": "action",
             "data": {"action": "next_target", "value": {"reason": "x"}}},
        ],
        "edges": [{"id": "e", "source": "t", "target": "a",
                   "sourceHandle": "out"}],
    }
    out = run_graph(doc, {"event": "manual"})
    assert out["decision"] == "next_target"
    assert out["actions"][0]["value"] == {"reason": "x"}


def test_failed_flow_retries_twice_then_stops():
    flow = _doc(failed_flow())
    assert run_graph(flow, {"event": "session.failed",
                            "failures": 1})["decision"] == "retry"
    assert run_graph(flow, {"event": "session.failed",
                            "failures": 3})["decision"] == "stop"


def test_a_flow_refuses_a_foreign_event():
    with pytest.raises(FlowError):
        run_graph(_doc(harvest_flow()), {"event": "session.failed"})


def test_flow_error_does_not_leak_a_bad_condition():
    doc = _doc(harvest_flow())
    doc["nodes"][1]["data"]["expr"] = "__import__('os')"
    with pytest.raises(FlowError):
        run_graph(doc, {"event": "harvest.done", "next_ep": 1,
                        "max_episodes": 2})


needs_lua = pytest.mark.skipif(not lua_sandbox.available(),
                               reason="lupa is not installed")


@needs_lua
def test_lua_node_can_decide():
    doc = {
        "nodes": [
            {"id": "t", "type": "trigger",
             "data": {"event": "harvest.done", "label": "start"}},
            {"id": "l", "type": "lua", "data": {"code": """
function main(ctx)
  if ctx.last_q and ctx.last_q > 0.8 then
    return {action = "stop", reason = "q is high enough"}
  end
  return {action = "continue"}
end
"""}},
        ],
        "edges": [{"id": "e", "source": "t", "target": "l",
                   "sourceHandle": "out"}],
    }
    good = run_graph(doc, {"event": "harvest.done", "last_q": 0.9})
    assert good["decision"] == "stop"
    assert good["reason"] == "q is high enough"
    again = run_graph(doc, {"event": "harvest.done", "last_q": 0.2})
    assert again["decision"] == "continue"


@needs_lua
def test_lua_sandbox_hides_the_dangerous_libraries():
    out = lua_sandbox.run("""
function main(ctx)
  local names = {"os", "io", "package", "debug", "load", "dofile", "require"}
  for _, name in ipairs(names) do
    if _G[name] ~= nil then return {reason = name .. " is reachable"} end
  end
  return {reason = "clean"}
end
""", {})
    assert out["reason"] == "clean"


@needs_lua
def test_lua_infinite_loop_is_stopped():
    with pytest.raises(ValueError, match="budget"):
        lua_sandbox.run("""
function main(ctx)
  while true do end
end
""", {})


@needs_lua
def test_lua_requires_a_main_function():
    with pytest.raises(ValueError, match="main"):
        lua_sandbox.run("return {action = 'continue'}", {})