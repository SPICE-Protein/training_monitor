# SPDX-License-Identifier: AGPL-3.0-or-later

"""Default flows a new project starts with.

`session` continues the same target until it reaches its step budget, then
moves on. `failed` retries a crashed session up to three times, then stops.
`harvest` is the older SPICE-named document and is kept for saved projects.
All are ordinary documents, so the editor can open and change them.
"""
from __future__ import annotations

import json


def _doc(nodes: list[dict], edges: list[dict]) -> str:
    return json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False)


def harvest_flow() -> str:
    return _doc(
        [
            {"id": "trigger", "type": "trigger",
             "position": {"x": 0, "y": 120},
             "data": {"event": "harvest.done", "label": "Harvest done"}},
            {"id": "done", "type": "condition",
             "position": {"x": 260, "y": 120},
             "data": {"expr": "ctx.next_ep >= ctx.max_episodes",
                      "label": "Protein finished?"}},
            {"id": "next", "type": "action",
             "position": {"x": 540, "y": 40},
             "data": {"action": "next_protein", "label": "Next protein"}},
            {"id": "again", "type": "action",
             "position": {"x": 540, "y": 200},
             "data": {"action": "continue", "label": "Continue"}},
        ],
        [
            {"id": "e1", "source": "trigger", "target": "done",
             "sourceHandle": "out"},
            {"id": "e2", "source": "done", "target": "next",
             "sourceHandle": "true", "label": "yes"},
            {"id": "e3", "source": "done", "target": "again",
             "sourceHandle": "false", "label": "no"},
        ])


def failed_flow() -> str:
    return _doc(
        [
            {"id": "trigger", "type": "trigger",
             "position": {"x": 0, "y": 120},
             "data": {"event": "session.failed", "label": "Session failed"}},
            {"id": "budget", "type": "condition",
             "position": {"x": 260, "y": 120},
             "data": {"expr": "ctx.failures >= 3",
                      "label": "Three failures?"}},
            {"id": "stop", "type": "action",
             "position": {"x": 540, "y": 40},
             "data": {"action": "stop",
                      "label": "Stop",
                      "value": {"reason": "three failed sessions"}}},
            {"id": "retry", "type": "action",
             "position": {"x": 540, "y": 200},
             "data": {"action": "retry", "label": "Retry"}},
        ],
        [
            {"id": "e1", "source": "trigger", "target": "budget",
             "sourceHandle": "out"},
            {"id": "e2", "source": "budget", "target": "stop",
             "sourceHandle": "true", "label": "yes"},
            {"id": "e3", "source": "budget", "target": "retry",
             "sourceHandle": "false", "label": "no"},
        ])


DEFAULTS = {"harvest": harvest_flow, "failed": failed_flow}


def session_flow() -> str:
    """The generic post-session flow: continue until the budget, then move on."""
    return _doc(
        [
            {"id": "trigger", "type": "trigger",
             "position": {"x": 0, "y": 120},
             "data": {"event": "session.done", "label": "Session done"}},
            {"id": "done", "type": "condition",
             "position": {"x": 260, "y": 120},
             "data": {"expr": "ctx.next_step >= ctx.max_steps",
                      "label": "Budget reached?"}},
            {"id": "next", "type": "action",
             "position": {"x": 540, "y": 40},
             "data": {"action": "next_target", "label": "Next run"}},
            {"id": "again", "type": "action",
             "position": {"x": 540, "y": 200},
             "data": {"action": "continue", "label": "Continue"}},
        ],
        [
            {"id": "e1", "source": "trigger", "target": "done",
             "sourceHandle": "out"},
            {"id": "e2", "source": "done", "target": "next",
             "sourceHandle": "true", "label": "yes"},
            {"id": "e3", "source": "done", "target": "again",
             "sourceHandle": "false", "label": "no"},
        ])


DEFAULTS["session"] = session_flow


def default_for(name: str) -> str:
    """A default flow by flow name or by the trigger it handles."""
    if name in DEFAULTS:
        return DEFAULTS[name]()
    if name in ("session.done", "harvest.done"):
        return session_flow()
    return failed_flow()


async def create_defaults(conn, project_id: str, kind: str) -> dict[str, str]:
    """Create the flows this project's profile starts with."""
    from ...profiles import registry
    from ...store import flows as flows_store
    created: dict[str, str] = {}
    for name in registry.get(kind).default_flows:
        created[name] = await flows_store.create(
            conn, project_id, name, default_for(name))
    return created
