# SPDX-License-Identifier: AGPL-3.0-or-later

"""Import SwanLab exports.

SwanLab exports are either one CSV per run (`step` plus metric columns, an
optional `config*.json` beside it) or a JSON document with a `runs` list.
Both become ordinary runs; a repeated import skips stored points.
"""
from __future__ import annotations

import asyncio
import csv
import json
import os
import time

from ..store import metrics, runs as runs_store


def _float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _config(path: str) -> dict:
    for name in sorted(os.listdir(path)):
        if name.startswith("config") and name.endswith(".json"):
            try:
                with open(os.path.join(path, name), encoding="utf-8") as handle:
                    return json.load(handle) or {}
            except (OSError, ValueError):
                return {}
    return {}


def _csv_points(path: str) -> tuple[list[tuple[str, float, float, float]], float]:
    points, last_step = [], 0.0
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            return points, 0.0
        step_key = next((name for name in reader.fieldnames
                         if name.lower() in ("step", "_step", "global_step")), "")
        for row in reader:
            step = _float(row.get(step_key, 0)) if step_key else 0.0
            if step is None:
                step = 0.0
            last_step = max(last_step, step)
            for key, value in row.items():
                if key == step_key:
                    continue
                number = _float(value)
                if number is not None:
                    points.append((str(key), step, 0.0, number))
    return points, last_step


def _dir_runs(path: str) -> list[dict]:
    runs = []
    for root, _, names in os.walk(path):
        for name in sorted(names):
            if not name.lower().endswith(".csv"):
                continue
            points, last_step = _csv_points(os.path.join(root, name))
            if not points:
                continue
            runs.append({"name": name[:-4], "config": _config(root),
                         "points": points, "state": "complete"})
    return runs


def _json_runs(payload) -> list[dict]:
    if isinstance(payload, dict) and isinstance(payload.get("runs"), list):
        return payload["runs"]
    if isinstance(payload, list):
        return payload
    raise ValueError("no runs in this JSON")


def _json_points(unit: dict) -> list[tuple[str, float, float, float]]:
    out = []
    raw = unit.get("metrics") or unit.get("history") or {}
    if isinstance(raw, list):
        for row in raw:
            if not isinstance(row, dict):
                continue
            step = _float(row.get("step", row.get("_step", 0))) or 0.0
            for key, value in row.items():
                if key in ("step", "_step"):
                    continue
                number = _float(value)
                if number is not None:
                    out.append((str(key), step, 0.0, number))
        return out
    for key, series in raw.items():
        if isinstance(series, list):
            for pair in series:
                if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                    step = _float(pair[0]) or 0.0
                    number = _float(pair[1])
                    if number is not None:
                        out.append((str(key), step, 0.0, number))
        else:
            number = _float(series)
            if number is not None:
                out.append((str(key), 0.0, 0.0, number))
    return out


def read_source(path: str) -> list[dict]:
    if os.path.isdir(path):
        runs = _dir_runs(path)
        if not runs:
            raise FileNotFoundError(f"no SwanLab CSV under {path}")
        return runs
    with open(path, encoding="utf-8") as handle:
        runs = _json_runs(json.load(handle))
    for unit in runs:
        unit.setdefault("points", _json_points(unit))
    return runs


async def import_path(conn, project_id: str, path: str, prefix: str = "") -> dict:
    total = {"runs": 0, "points": 0, "skipped": 0, "run_ids": [], "tags": {}}
    units = await asyncio.to_thread(read_source, path)
    for unit in units:
        name = str(unit.get("name") or unit.get("run_id") or "swanlab")
        key = f"{prefix}{name}"
        run_id = await runs_store.upsert(
            conn, project_id, key, name=name,
            state=str(unit.get("state") or "complete").lower(),
            config=unit.get("config") or {}, tags=["swanlab"])
        points = unit.get("points") or []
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