# SPDX-License-Identifier: AGPL-3.0-or-later

"""Built-in flows that reproduce the supervisor's behaviour.

`harvest` continues the same protein until it reaches max_episodes, then
moves on. `failed` retries a crashed session up to three times, then stops.
Both are ordinary documents, so the editor can open and change them.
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


def default_for(trigger: str) -> str:
    name = "harvest" if trigger == "harvest.done" else "failed"
    return DEFAULTS[name]()