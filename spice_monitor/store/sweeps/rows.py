# SPDX-License-Identifier: AGPL-3.0-or-later

"""Turning storage rows into the documents the API returns."""
from __future__ import annotations

import json

from .spec import TRIAL_STATES

def _row(item: dict | None) -> dict | None:
    if item is None:
        return None
    try:
        item["spec"] = json.loads(item.get("spec") or "{}")
    except ValueError:
        item["spec"] = {}
    return item


def _trial(item: dict) -> dict:
    try:
        item["params"] = json.loads(item.get("params") or "{}")
    except ValueError:
        item["params"] = {}
    return item


def _counts(trials: list[dict]) -> dict:
    counts = {state: 0 for state in TRIAL_STATES}
    for trial in trials:
        counts[trial["state"]] = counts.get(trial["state"], 0) + 1
    counts["total"] = len(trials)
    return counts
