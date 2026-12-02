# SPDX-License-Identifier: AGPL-3.0-or-later

"""External parameter suggesters.

Optuna and Ray Tune are libraries with their own study state. Rather than
reimplement either, a sweep names an external command and this module speaks
one JSON document to it: the declared space, the trials already finished
(with their objective values) and how many suggestions are wanted. The
command writes a JSON list of parameter objects. A small Optuna or Ray script
is then a dozen lines and the monitor does not grow a dependency on either.

Commands are split with `shlex` and run without a shell, with a timeout.
"""
from __future__ import annotations

import json
import shlex
import subprocess

METHODS = ("optuna", "ray", "external")


class SuggestError(ValueError):
    pass


def external(command: str, params: dict, history: list[dict], count: int,
             seed: int, timeout: float = 30.0) -> list[dict]:
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise SuggestError(f"cannot parse suggester command: {exc}") from exc
    if not argv:
        raise SuggestError("suggester command is empty")
    payload = json.dumps({"params": params, "history": history,
                          "count": count, "seed": seed})
    try:
        done = subprocess.run(argv, input=payload, capture_output=True,
                              text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SuggestError(f"suggester failed: {exc}") from exc
    if done.returncode != 0:
        raise SuggestError(
            f"suggester exited {done.returncode}: {done.stderr.strip()[:500]}")
    try:
        rows = json.loads(done.stdout or "[]")
    except ValueError as exc:
        raise SuggestError(f"suggester did not return JSON: {exc}") from exc
    if not isinstance(rows, list):
        raise SuggestError("suggester must return a JSON list")
    out = []
    for row in rows[:count]:
        if not isinstance(row, dict) or set(row) != set(params):
            raise SuggestError(
                "each suggestion must carry exactly the declared parameters")
        clean = {}
        for key, value in row.items():
            if isinstance(value, (dict, list, tuple)) or value is None:
                raise SuggestError(f"parameter {key!r} must be a scalar")
            clean[key] = value
        out.append(clean)
    if not out:
        raise SuggestError("suggester returned no suggestions")
    return out