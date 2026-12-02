# SPDX-License-Identifier: AGPL-3.0-or-later

"""LLM-as-a-judge through a project's own command.

The monitor does not ship a model client and does not pick a rubric. A
project stores `config.judge.command`; the monitor sends one JSON document
to that command on stdin and reads scores back from stdout. The command can
be a cloud model, a local model, or a deterministic script in CI.

Input:

    {"rubric": str, "trace_id": str, "spans": [{...}]}

Output is either one verdict object or a list of them:

    {"score": 0.7, "comment": "looks right", "span_id": "s1"}

`span_id` is optional; without it the score lands on the trace. A score has
to be a finite number, because the trace roll-up averages them.
"""
from __future__ import annotations

import json
import math
import shlex
import subprocess


class JudgeError(ValueError):
    pass


def _verdicts(raw: object) -> list[dict]:
    rows = raw if isinstance(raw, list) else [raw]
    out = []
    for row in rows:
        if not isinstance(row, dict) or "score" not in row:
            raise JudgeError(
                "the judge must return objects with a numeric `score`")
        value = row.get("score")
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(float(value)):
            raise JudgeError("`score` must be a finite number")
        span_id = row.get("span_id") or ""
        if not isinstance(span_id, str):
            raise JudgeError("`span_id` must be a string")
        comment = row.get("comment") or ""
        if not isinstance(comment, str):
            raise JudgeError("`comment` must be a string")
        out.append({"score": float(value), "span_id": span_id,
                    "comment": comment[:4000]})
    if not out:
        raise JudgeError("the judge returned no verdicts")
    return out


def call(command: str, payload: dict, timeout: float = 60.0):
    """Run a JSON-in, JSON-out command. Blocking; call it from a worker thread."""
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise JudgeError(f"cannot parse command: {exc}") from exc
    if not argv:
        raise JudgeError("command is empty")
    try:
        done = subprocess.run(argv, input=json.dumps(payload),
                              capture_output=True, text=True,
                              timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise JudgeError(f"command failed: {exc}") from exc
    if done.returncode != 0:
        raise JudgeError(
            f"command exited {done.returncode}: {done.stderr.strip()[:500]}")
    try:
        return json.loads(done.stdout or "null")
    except ValueError as exc:
        raise JudgeError(f"command did not return JSON: {exc}") from exc


def run(command: str, payload: dict, timeout: float = 60.0) -> list[dict]:
    """Score a trace: the command returns one verdict or a list of them."""
    return _verdicts(call(command, payload, timeout))