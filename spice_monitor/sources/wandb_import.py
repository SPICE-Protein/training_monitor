# SPDX-License-Identifier: AGPL-3.0-or-later

"""Import Weights & Biases runs from an export.

Two offline shapes are supported: a JSON export (`{"runs": [...]}`) and the
`wandb/run-*/files/` directory a local run leaves behind (`wandb-summary.json`,
`wandb-history.jsonl`, optional `config.json`). History rows carry `_step` and
`_timestamp`; every other numeric field is a metric. Re-importing skips points
already in the database.
"""
from __future__ import annotations

import asyncio
import json
import os
import time

from ..store import metrics, runs as runs_store

META = {"_step", "_timestamp", "_runtime", "_wandb", "step", "timestamp"}


def _numeric(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _config(path: str) -> dict:
    json_path = os.path.join(path, "config.json")
    if os.path.isfile(json_path):
        try:
            with open(json_path, encoding="utf-8") as handle:
                return json.load(handle) or {}
        except ValueError:
            return {}
    yaml_path = os.path.join(path, "config.yaml")
    if os.path.isfile(yaml_path):
        out = {}
        with open(yaml_path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if ":" in line and not line.startswith((" ", "\t", "#")):
                    key, value = line.split(":", 1)
                    out[key.strip()] = value.strip().strip("'\"")
        return out
    return {}


def _history(rows: list[dict]) -> list[tuple[str, float, float, float]]:
    points = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        step = row.get("_step", row.get("step", 0))
        wall = row.get("_timestamp", row.get("timestamp", 0)) or 0
        try:
            step = float(step)
            wall = float(wall)
        except (TypeError, ValueError):
            continue
        if wall > 1e11:
            wall /= 1000.0
        for key, value in row.items():
            if key in META or not _numeric(value):
                continue
            points.append((str(key), step, wall, float(value)))
    return points


def _summary(summary: dict, step: float) -> list[tuple[str, float, float, float]]:
    return [(str(key), step, 0.0, float(value))
            for key, value in (summary or {}).items()
            if _numeric(value) and key not in META]


def _dir_runs(path: str) -> list[dict]:
    runs = []
    for root, _, names in os.walk(path):
        if "wandb-summary.json" not in names:
            continue
        with open(os.path.join(root, "wandb-summary.json"), encoding="utf-8") as f:
            summary = json.load(f) or {}
        history = []
        hist_path = os.path.join(root, "wandb-history.jsonl")
        if os.path.isfile(hist_path):
            with open(hist_path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    try:
                        history.append(json.loads(line))
                    except ValueError:
                        continue
        runs.append({"name": os.path.basename(os.path.dirname(root.rstrip("/")))
                     or os.path.basename(root),
                     "config": _config(root), "summary": summary,
                     "history": history, "state": "complete"})
    return runs


def _json_runs(payload) -> list[dict]:
    if isinstance(payload, dict) and isinstance(payload.get("runs"), list):
        return payload["runs"]
    if isinstance(payload, list):
        return payload
    raise ValueError("no runs in this JSON")


def read_source(path: str) -> list[dict]:
    if os.path.isdir(path):
        runs = _dir_runs(path)
        if not runs:
            raise FileNotFoundError(f"no wandb-summary.json under {path}")
        return runs
    with open(path, encoding="utf-8") as handle:
        return _json_runs(json.load(handle))


async def import_path(conn, project_id: str, path: str, prefix: str = "") -> dict:
    total = {"runs": 0, "points": 0, "skipped": 0, "run_ids": [], "tags": {}}
    used: dict[str, str] = {}
    units = await asyncio.to_thread(read_source, path)
    for unit in units:
        name = str(unit.get("name") or unit.get("run_id") or "wandb")
        key = f"{prefix}{name}"
        if key in used and used[key] != name:
            key = f"{key}-{len(used)}"
        used.setdefault(key, name)
        run_id = await runs_store.upsert(
            conn, project_id, key, name=name,
            state=str(unit.get("state") or "complete").lower(),
            config=unit.get("config") or {}, tags=["wandb"])
        history = unit.get("history") or []
        points = _history(history)
        last_step = max([p[1] for p in points], default=0.0)
        points += _summary(unit.get("summary") or {}, last_step)
        existing = await metrics.measured_for(
            conn, run_id, [(tag, step) for tag, step, _, _ in points])
        attempts: dict[tuple[str, float], int] = {}
        rows = []
        for tag, step, wall, value in points:
            if (tag, step, value) in existing:
                total["skipped"] += 1
                continue
            attempt = attempts.get((tag, step), 0)
            attempts[(tag, step)] = attempt + 1
            existing.add((tag, step, value))
            rows.append((tag, step, attempt, value, wall or time.time()))
        if rows:
            await metrics.log_points(conn, run_id, rows)
            await runs_store.touch(conn, run_id)
            total["points"] += len(rows)
            for tag, *_ in rows:
                total["tags"][tag] = total["tags"].get(tag, 0) + 1
        total["runs"] += 1
        total["run_ids"].append(run_id)
    await conn.commit()
    return total