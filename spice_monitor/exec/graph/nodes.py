# SPDX-License-Identifier: AGPL-3.0-or-later

"""Node catalog and validation for run DAGs.

A run DAG differs from a flow in what a node does and how long it lives. A
flow node is a pure function that returns a decision; a graph node starts a
run or a session, waits for it, and passes values to the nodes behind it. The
catalog stays deliberately small: run, session, eval, state, condition,
merge and note. No arbitrary script node, because that turns the monitor into
a general workflow engine.

Validation lives next to the catalog so the editor, the API and the runtime
cannot disagree about what is runnable.
"""
from __future__ import annotations

from ..flow.expr import EvalError, evaluate_bool

NODE_TYPES = [
    {
        "type": "run",
        "title": "Run",
        "description": "Create or find a tracked run. Finishes as soon as the run exists.",
        "fields": [
            {"name": "run_key", "label": "Run key", "type": "text",
             "required": True, "placeholder": "run-1"},
            {"name": "name", "label": "Display name", "type": "text"},
            {"name": "config", "label": "Run config (JSON)", "type": "json"},
        ],
        "outputs": ["run"],
    },
    {
        "type": "session",
        "title": "Session",
        "description": "Run the executor over a list of targets. Finishes when the job is terminal.",
        "fields": [
            {"name": "targets", "label": "Targets (comma separated run keys)",
             "type": "text", "required": True, "placeholder": "run-a, run-b"},
            {"name": "max_steps", "label": "Step budget", "type": "number"},
            {"name": "max_hours", "label": "Session hours", "type": "number"},
            {"name": "fresh_state", "label": "Start from a fresh state", "type": "bool"},
        ],
        "outputs": ["job", "sessions"],
    },
    {
        "type": "eval",
        "title": "Evaluate",
        "description": "Read a run's latest metrics and test an expression. Never fails on a false test.",
        "fields": [
            {"name": "run_key", "label": "Run key", "type": "text",
             "required": True},
            {"name": "expr", "label": "Test", "type": "expr",
             "placeholder": "ctx.loss < 0.2"},
        ],
        "outputs": ["metrics"],
    },
    {
        "type": "state",
        "title": "State merge",
        "description": "Merge a session output directory into the profile's state, when the profile has one.",
        "fields": [
            {"name": "path", "label": "Output directory", "type": "text",
             "required": True},
        ],
        "outputs": ["state"],
    },
    {
        "type": "condition",
        "title": "Condition",
        "description": "Boolean expression over ctx. Branches on true and false.",
        "fields": [
            {"name": "expr", "label": "Expression", "type": "expr", "required": True},
        ],
        "ports_out": ["true", "false"],
    },
    {
        "type": "merge",
        "title": "Merge",
        "description": "Join branches. Runs once every incoming branch has finished or skipped.",
        "fields": [],
        "ports_out": ["out"],
    },
    {
        "type": "note",
        "title": "Note",
        "description": "Comment. Never executed.",
        "fields": [{"name": "text", "label": "Text", "type": "textarea"}],
        "ports_out": [],
    },
    {
        "type": "container",
        "title": "Container Step",
        "description": "Run a containerised step (preprocess, export, eval) with optional step caching.",
        "fields": [
            {"name": "image", "label": "Container image", "type": "text",
             "required": True, "placeholder": "python:3.11-slim"},
            {"name": "command", "label": "Command", "type": "text",
             "required": True, "placeholder": "python preprocess.py"},
            {"name": "cache", "label": "Enable step cache", "type": "bool"},
            {"name": "adapter", "label": "Adapter (k8s or docker)",
             "type": "text", "placeholder": "docker"},
        ],
        "outputs": ["container"],
    },
]

_BY_TYPE = {node["type"]: node for node in NODE_TYPES}
# Graphs saved before the neutral name use `harvest` for the same node.
_BY_TYPE["harvest"] = _BY_TYPE["state"]
DEFAULT_PORT = "out"


def catalog() -> list[dict]:
    return NODE_TYPES


def ports(node_type: str) -> list[str]:
    return _BY_TYPE.get(node_type, {}).get("ports_out", [DEFAULT_PORT])


def validate(doc: dict) -> list[str]:
    """Return human-readable problems. An empty list means the graph can run."""
    problems: list[str] = []
    nodes = doc.get("nodes")
    edges = doc.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        return ["graph document must contain nodes and edges lists"]
    if not nodes:
        return ["graph has no nodes"]
    ids = [node.get("id") for node in nodes]
    if any(not node_id for node_id in ids):
        problems.append("every node needs an id")
    if len(ids) != len(set(ids)):
        problems.append("node ids are not unique")
    by_id = {node.get("id"): node for node in nodes}
    for node in nodes:
        node_type = node.get("type")
        if node_type not in _BY_TYPE:
            problems.append(f"unknown node type {node_type!r}")
            continue
        data = node.get("data") or {}
        fields = _BY_TYPE[node_type]["fields"]
        for field in fields:
            name = field["name"]
            value = data.get(name)
            # A graph saved before the generic name still says `queue`.
            if (node_type == "session" and name == "targets"
                    and not str(value or "").strip()):
                value = data.get("queue")
            if field.get("required") and not str(value or "").strip():
                problems.append(
                    f"{node_type} node {node.get('id')} needs {name}")
        if node_type == "condition" and str(data.get("expr") or "").strip():
            problem = _expression_problem(str(data["expr"]))
            if problem:
                problems.append(f"condition {node.get('id')}: {problem}")
        if node_type == "eval" and str(data.get("expr") or "").strip():
            problem = _expression_problem(str(data["expr"]))
            if problem:
                problems.append(f"eval {node.get('id')}: {problem}")
        if node_type == "run" and data.get("config") not in (None, ""):
            if not isinstance(data["config"], (dict, str)):
                problems.append(f"run {node.get('id')} config must be an object")

    incoming: dict[str, list[dict]] = {}
    for edge in edges:
        src, dst = edge.get("source"), edge.get("target")
        if edge.get("id") is not None and not isinstance(edge.get("id"), str):
            problems.append("edge ids must be strings")
        if src not in by_id or dst not in by_id:
            problems.append(f"edge {edge.get('id')} points at a missing node")
            continue
        handle = edge.get("sourceHandle") or DEFAULT_PORT
        allowed = ports(by_id[src].get("type"))
        if allowed and handle not in allowed:
            problems.append(
                f"edge {edge.get('id')} from {src} uses port {handle!r}, allowed {allowed}")
        if by_id[src].get("type") == "note":
            problems.append(f"note {src} cannot have outgoing edges")
        incoming.setdefault(dst, []).append(edge)
    problems += _cycles(nodes, edges)
    for node in nodes:
        node_id, node_type = node.get("id"), node.get("type")
        if node_type == "note" and incoming.get(node_id):
            problems.append(f"note {node_id} cannot have incoming edges")
    problems += _duplicate_edges(edges)
    if not problems:
        problems += _ports_cover(nodes, edges, by_id)
    return problems


def _expression_problem(expression: str) -> str:
    try:
        evaluate_bool(expression, {})
    except EvalError as exc:
        return str(exc)
    except (TypeError, ZeroDivisionError):
        # The syntax and whitelist passed; the expression only failed because
        # the empty context has no numbers yet. That is a run-time concern.
        return ""
    return ""


def _duplicate_edges(edges: list[dict]) -> list[str]:
    seen, problems = set(), []
    for edge in edges:
        key = (edge.get("source"), edge.get("sourceHandle") or DEFAULT_PORT,
               edge.get("target"))
        if key in seen:
            problems.append(f"duplicate edge {edge.get('id')}")
        seen.add(key)
    return problems


def _cycles(nodes: list[dict], edges: list[dict]) -> list[str]:
    adj: dict[str, list[str]] = {}
    for edge in edges:
        adj.setdefault(edge.get("source"), []).append(edge.get("target"))
    colour: dict[str, int] = {}

    def walk(node_id: str) -> bool:
        colour[node_id] = 1
        for nxt in adj.get(node_id, []):
            if colour.get(nxt) == 1:
                return True
            if colour.get(nxt, 0) == 0 and walk(nxt):
                return True
        colour[node_id] = 2
        return False

    for node in nodes:
        node_id = node.get("id")
        if colour.get(node_id, 0) == 0 and walk(node_id):
            return ["graph contains a cycle; a run DAG is acyclic"]
    return []


def _ports_cover(nodes, edges, by_id) -> list[str]:
    """A condition has to lead somewhere. One port may end the branch, but a
    condition wired to nothing is a graph that silently does nothing."""
    problems: list[str] = []
    adj: dict[tuple[str, str], list[str]] = {}
    for edge in edges:
        handle = edge.get("sourceHandle") or DEFAULT_PORT
        adj.setdefault((edge.get("source"), handle), []).append(edge.get("target"))
    for node in nodes:
        if node.get("type") != "condition":
            continue
        if not any(adj.get((node.get("id"), port)) for port in ("true", "false")):
            problems.append(
                f"condition {node.get('id')} has no outgoing edge on either port")
    return problems