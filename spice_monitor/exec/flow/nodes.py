# SPDX-License-Identifier: AGPL-3.0-or-later

"""Node catalog and graph validation.

The catalog is what the editor renders; validation is what keeps a saved
graph executable. Both live here so the UI and the runtime cannot drift.
"""
from __future__ import annotations

# `next_target` is the generic name for finishing the current run and moving
# to the next one in the queue. `next_protein` is kept because the SPICE
# preset flow and existing saved flows use it.
ACTIONS = ["continue", "next_target", "next_protein", "retry", "stop",
           "patch_spec", "annotate", "notify", "blacklist"]
TRIGGERS = ["session.done", "harvest.done", "session.failed", "run.finished", "manual",
            "run.stalled", "run.diverged", "run.nan"]
PORTS = {"condition": ["true", "false"], "lua": ["out"]}

NODE_TYPES = [
    {
        "type": "trigger",
        "title": "Trigger",
        "description": "Where the flow starts. Exactly one per flow.",
        "fields": [{"name": "event", "label": "Event", "type": "select",
                    "options": TRIGGERS}],
        "ports_out": ["out"],
    },
    {
        "type": "condition",
        "title": "Condition",
        "description": "Boolean expression over ctx. Branches on true and false.",
        "fields": [{"name": "expr", "label": "Expression", "type": "expr",
                    "placeholder": "ctx.next_step < ctx.max_steps"}],
        "ports_out": ["true", "false"],
    },
    {
        "type": "lua",
        "title": "Lua",
        "description": "User script. Define main(ctx) returning {port, action, patch}.",
        "fields": [{"name": "code", "label": "Script", "type": "code",
                    "language": "lua"}],
        "ports_out": ["out"],
    },
    {
        "type": "action",
        "title": "Action",
        "description": "What the executor should do next.",
        "fields": [
            {"name": "action", "label": "Action", "type": "select",
             "options": ACTIONS},
            {"name": "value", "label": "Value (JSON)", "type": "json"},
        ],
        "ports_out": ["out"],
    },
    {
        "type": "merge",
        "title": "Merge",
        "description": "Join branches back together.",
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
]

_BY_TYPE = {n["type"]: n for n in NODE_TYPES}


def catalog() -> list[dict]:
    return NODE_TYPES


def _outgoing(doc: dict) -> dict[tuple[str, str], list[str]]:
    out: dict[tuple[str, str], list[str]] = {}
    for edge in doc.get("edges", []):
        handle = edge.get("sourceHandle") or "out"
        out.setdefault((edge.get("source"), handle), []).append(edge.get("target"))
    return out


def validate(doc: dict) -> list[str]:
    """Return human-readable problems; an empty list means runnable."""
    problems: list[str] = []
    nodes = doc.get("nodes") or []
    edges = doc.get("edges") or []
    if not isinstance(nodes, list) or not isinstance(edges, list):
        return ["flow document must contain nodes and edges lists"]
    ids = [n.get("id") for n in nodes]
    if len(ids) != len(set(ids)):
        problems.append("node ids are not unique")
    by_id = {n.get("id"): n for n in nodes}
    triggers = [n for n in nodes if n.get("type") == "trigger"]
    if len(triggers) != 1:
        problems.append(f"flow needs exactly one trigger, found {len(triggers)}")
    for node in nodes:
        t = node.get("type")
        if t not in _BY_TYPE:
            problems.append(f"unknown node type {t!r}")
            continue
        data = node.get("data") or {}
        if t == "trigger" and data.get("event") not in TRIGGERS:
            problems.append(f"trigger event {data.get('event')!r} is not known")
        if t == "action" and data.get("action") not in ACTIONS:
            problems.append(f"action {data.get('action')!r} is not known")
        if t == "condition" and not str(data.get("expr") or "").strip():
            problems.append(f"condition {node.get('id')} has an empty expression")
        if t == "lua" and "function main" not in str(data.get("code") or ""):
            problems.append(f"lua node {node.get('id')} must define function main(ctx)")
    for edge in edges:
        src, dst = edge.get("source"), edge.get("target")
        if src not in by_id or dst not in by_id:
            problems.append(f"edge {edge.get('id')} points at a missing node")
            continue
        handle = edge.get("sourceHandle") or "out"
        allowed = _BY_TYPE.get(by_id[src].get("type"), {}).get("ports_out", ["out"])
        if allowed and handle not in allowed:
            problems.append(
                f"edge from {src} uses port {handle!r}, allowed {allowed}")
    problems += _cycles(nodes, edges)
    problems += _reachability(nodes, edges, triggers, by_id)
    return problems


def _cycles(nodes: list[dict], edges: list[dict]) -> list[str]:
    adj: dict[str, list[str]] = {}
    for e in edges:
        adj.setdefault(e.get("source"), []).append(e.get("target"))
    colour: dict[str, int] = {}

    def walk(n: str) -> bool:
        colour[n] = 1
        for m in adj.get(n, []):
            if colour.get(m) == 1:
                return True
            if colour.get(m, 0) == 0 and walk(m):
                return True
        colour[n] = 2
        return False

    for node in nodes:
        if colour.get(node.get("id"), 0) == 0 and walk(node.get("id")):
            return ["flow contains a cycle; loops must be avoided"]
    return []


def _reachability(nodes, edges, triggers, by_id) -> list[str]:
    if len(triggers) != 1:
        return []
    adj: dict[str, list[str]] = {}
    for e in edges:
        adj.setdefault(e.get("source"), []).append(e.get("target"))
    seen, stack = set(), [triggers[0].get("id")]
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        stack.extend(adj.get(n, []))
    unreachable = [n.get("id") for n in nodes
                   if n.get("id") not in seen and n.get("type") != "note"]
    problems = []
    if unreachable:
        problems.append(f"nodes unreachable from the trigger: {unreachable}")
    # A lua node can return any action, so it counts as a decider too.
    deciders = ("action", "lua")
    if not any(by_id[i].get("type") in deciders for i in seen if i in by_id):
        problems.append(
            "no action or lua node is reachable from the trigger")
    return problems