# SPDX-License-Identifier: AGPL-3.0-or-later

"""Walk a flow document and collect a decision.

Nodes never touch the outside world. They append to a decision object, and
the executor applies it once, after the whole flow has run. If a node raises,
times out or the decision is not valid, the executor ignores the run and
falls back to its conservative default (continue the same target).
"""
from __future__ import annotations

from . import lua_sandbox
from .expr import EvalError, evaluate_bool
from .nodes import ACTIONS, validate

MAX_STEPS = 500
MAX_VISITS_PER_NODE = 20


class FlowError(ValueError):
    pass


def _edge_map(doc: dict) -> dict[tuple[str, str], list[str]]:
    out: dict[tuple[str, str], list[str]] = {}
    for edge in doc.get("edges") or []:
        handle = edge.get("sourceHandle") or "out"
        out.setdefault((edge.get("source"), handle), []).append(edge.get("target"))
    return out


def run_graph(doc: dict, ctx: dict) -> dict:
    """Execute the graph against `ctx` and return the decision object."""
    problems = validate(doc)
    if problems:
        raise FlowError("; ".join(problems))
    nodes = {n["id"]: n for n in doc["nodes"]}
    trigger = next(n for n in doc["nodes"] if n["type"] == "trigger")
    expected = trigger["data"].get("event")
    if ctx.get("event") and expected and ctx["event"] != expected:
        raise FlowError(
            f"flow triggers on {expected!r}, context is {ctx['event']!r}")
    edges = _edge_map(doc)

    decision: dict = {
        "decision": None, "patch": {}, "actions": [], "annotations": [],
        "notifications": [], "blacklist": [], "trace": [], "reason": "",
    }
    visits: dict[str, int] = {}
    stack: list[tuple[str, str | None]] = [(trigger["id"], None)]
    steps = 0
    while stack:
        node_id, inbound = stack.pop(0)
        steps += 1
        if steps > MAX_STEPS:
            raise FlowError("flow exceeded the step budget")
        visits[node_id] = visits.get(node_id, 0) + 1
        if visits[node_id] > MAX_VISITS_PER_NODE:
            raise FlowError(f"node {node_id} visited too often")
        node = nodes.get(node_id)
        if node is None:
            continue
        port, value = _run_node(node, ctx, decision)
        decision["trace"].append({
            "node": node_id, "type": node.get("type"),
            "port": port, "value": value, "in": inbound,
        })
        for target in edges.get((node_id, port), []):
            stack.append((target, node_id))
    return decision


def _run_node(node: dict, ctx: dict, decision: dict) -> tuple[str, object]:
    kind = node.get("type")
    data = node.get("data") or {}
    if kind in ("trigger", "merge", "note"):
        return "out", None
    if kind == "condition":
        try:
            ok = evaluate_bool(str(data.get("expr") or ""), ctx)
        except EvalError as exc:
            raise FlowError(f"condition {node.get('id')}: {exc}") from exc
        return ("true" if ok else "false"), ok
    if kind == "action":
        action = data.get("action")
        if action not in ACTIONS:
            raise FlowError(f"unknown action {action!r}")
        value = data.get("value")
        decision["actions"].append({"action": action, "value": value})
        # `next_target` is the name the docs and the executor use; the older
        # `next_protein` still works. Both must set the decision, otherwise an
        # action node appends to `actions` and the executor falls back to
        # `continue`, silently ignoring the branch.
        if action in ("continue", "next_target", "next_protein", "retry", "stop"):
            decision["decision"] = action
        elif action == "patch_spec" and isinstance(value, dict):
            decision["patch"].update(value)
        elif action == "annotate":
            decision["annotations"].append(str(value or ""))
        elif action == "notify":
            decision["notifications"].append(value if isinstance(value, dict)
                                             else {"target": str(value or "")})
        elif action == "blacklist":
            decision["blacklist"].append(str(value or ctx.get("tag", "")))
        return "out", action
    if kind == "lua":
        result = lua_sandbox.run(str(data.get("code") or ""), ctx)
        port = str(result.get("port") or "out")
        if result.get("action") in ACTIONS:
            action = result["action"]
            decision["actions"].append({"action": action,
                                        "value": result.get("value")})
            if action in ("continue", "next_target", "next_protein", "retry", "stop"):
                decision["decision"] = action
            elif action == "patch_spec" and isinstance(result.get("patch"), dict):
                decision["patch"].update(result["patch"])
            elif action == "annotate":
                decision["annotations"].append(str(result.get("value") or ""))
            elif action == "notify":
                decision["notifications"].append({"target": str(result.get("value") or "")})
            elif action == "blacklist":
                decision["blacklist"].append(str(result.get("value") or ctx.get("tag", "")))
        if isinstance(result.get("patch"), dict):
            decision["patch"].update(result["patch"])
        if result.get("reason"):
            decision["reason"] = str(result["reason"])
        return port, result.get("value")
    raise FlowError(f"unknown node type {kind!r}")