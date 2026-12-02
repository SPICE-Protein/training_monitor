# SPDX-License-Identifier: AGPL-3.0-or-later

"""One evaluation item through the project's own command.

The command reads `{rubric, set, item}` on stdin, calls whatever model it
likes, and prints one object:

    {"output": "Paris", "score": 1.0, "comment": "exact"}

`output` and `comment` are free text; `score` must be a finite number
because runs average it. A list is accepted and only its first entry is
used, which lets a script that always returns a list serve both the trace
judge and an evaluation set.
"""
from __future__ import annotations

import math

from .judge import JudgeError, call


def judge(command: str, payload: dict, timeout: float = 60.0) -> dict:
    """Run one item. Blocking; call it from a worker thread."""
    raw = call(command, payload, timeout)
    if isinstance(raw, list):
        raw = raw[0] if raw else None
    if not isinstance(raw, dict):
        raise JudgeError("the command must print one object per item")
    score = raw.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)) \
            or not math.isfinite(float(score)):
        raise JudgeError("`score` must be a finite number")
    output = raw.get("output") or ""
    comment = raw.get("comment") or ""
    if not isinstance(output, str) or not isinstance(comment, str):
        raise JudgeError("`output` and `comment` must be strings")
    return {"output": output[:20000], "score": float(score),
            "comment": comment[:4000]}