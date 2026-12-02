# SPDX-License-Identifier: AGPL-3.0-or-later

"""Import runs that MLflow exported.

Two shapes cover the offline cases: an MLflow REST payload (`{"runs": [...]}`,
one `{"info", "data"}` object, or a bare list) and a file-store directory
(`mlruns/<experiment>/<run_id>/` with `meta.yaml`, `params/`, `metrics/` and
`tags/`). Nothing here talks to an MLflow server, so a lab can hand over a
directory or a JSON dump and keep its history.

Metric values arrive in three shapes in the wild: a list of
`{key, value, step, timestamp}` records, a mapping of tag to the latest value,
or a mapping of tag to `{step: value}`. All three end up as the same rows.
Re-importing the same source skips what is already stored.
"""
from __future__ import annotations

import asyncio
import json
import os
import time

from ..store import metrics, runs as runs_store

STATE = {"FINISHED": "complete", "FAILED": "error", "KILLED": "canceled",
         "RUNNING": "running", "SCHEDULED": "queued"}


def _coerce(text):
    if not isinstance(text, str):
        return text
    try:
        return json.loads(text)
    except ValueError:
        return text


def _unit(record: dict) -> dict:
    """One run in the shape this module works with."""
    info = record.get("info") or {}
    data = record.get("data") or {}
    params = data.get("params") or record.get("params") or {}
    tags = data.get("tags") or record.get("tags") or {}
    if isinstance(tags, list):
        tags = {item.get("key", ""): item.get("value", "") for item in tags
                if isinstance(item, dict)}
    metrics_raw = data.get("metrics") or record.get("metrics") or {}
    return {
        "run_id": str(info.get("run_id") or record.get("run_id") or ""),
        "name": str(info.get("run_name") or tags.get("mlflow.runName")
                    or info.get("run_id") or record.get("run_name") or ""),
        "status": str(info.get("status") or record.get("status") or "FINISHED"),
        "start": info.get("start_time") or record.get("start_time") or 0,
        "end": info.get("end_time") or record.get("end_time") or 0,
        "params": {str(key): _coerce(value) for key, value in params.items()},
        "tags": {str(key): str(value) for key, value in tags.items()},
        "metrics": metrics_raw,
    }


def _points(metrics_raw: dict) -> list[tuple[str, float, float, float]]:
    out = []
    for tag, raw in (metrics_raw or {}).items():
        if isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                value = item.get("value")
                if value is None:
                    continue
                wall = item.get("timestamp") or item.get("wall") or 0
                if wall and float(wall) > 1e11:
                    wall = float(wall) / 1000.0
                out.append((str(item.get("key") or tag),
                            float(item.get("step") or 0), float(wall or 0),
                            float(value)))
        elif isinstance(raw, dict):
            for step, value in raw.items():
                if value is None:
                    continue
                try:
                    step_number = float(step)
                except (TypeError, ValueError):
                    continue
                out.append((tag, step_number, 0.0, float(value)))
        elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
            out.append((tag, 0.0, 0.0, float(raw)))
    return out


def _json_runs(payload) -> list[dict]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        raise ValueError("expected MLflow runs JSON")
    if isinstance(payload.get("runs"), list):
        return [item for item in payload["runs"] if isinstance(item, dict)]
    if "info" in payload or "data" in payload:
        return [payload]
    raise ValueError("no runs in this JSON")


def _yaml_lines(path: str) -> dict:
    out = {}
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if ":" not in line or line.startswith((" ", "\t", "#")):
                continue
            key, value = line.split(":", 1)
            value = value.strip()
            if value.startswith(("'", '"')) and value.endswith(("'", '"')):
                value = value[1:-1]
            out[key.strip()] = value
    return out


def _read_dir(path: str) -> list[dict]:
    found = []
    for root, _, names in os.walk(path):
        if "meta.yaml" not in names:
            continue
        meta = _yaml_lines(os.path.join(root, "meta.yaml"))
        params, tags = {}, {}
        for folder, target, cast in (("params", params, _coerce),
                                     ("tags", tags, str)):
            directory = os.path.join(root, folder)
            if not os.path.isdir(directory):
                continue
            for name in os.listdir(directory):
                with open(os.path.join(directory, name), encoding="utf-8",
                          errors="replace") as handle:
                    target[name] = cast(handle.read().strip())
        metrics_raw: dict[str, list[dict]] = {}
        metric_dir = os.path.join(root, "metrics")
        if os.path.isdir(metric_dir):
            for name in os.listdir(metric_dir):
                rows = []
                with open(os.path.join(metric_dir, name), encoding="utf-8",
                          errors="replace") as handle:
                    for line in handle:
                        parts = line.split()
                        if len(parts) != 3:
                            continue
                        try:
                            rows.append({"timestamp": float(parts[0]),
                                         "value": float(parts[1]),
                                         "step": float(parts[2])})
                        except ValueError:
                            continue
                metrics_raw[name] = rows
        found.append({
            "info": {"run_id": meta.get("run_id") or os.path.basename(root),
                     "run_name": tags.get("mlflow.runName", ""),
                     "status": meta.get("status", "FINISHED"),
                     "start_time": float(meta.get("start_time") or 0),
                     "end_time": float(meta.get("end_time") or 0)},
            "data": {"params": params, "tags": tags, "metrics": metrics_raw},
        })
    return found


def read_source(path: str) -> list[dict]:
    if os.path.isdir(path):
        units = _read_dir(path)
        if not units:
            raise FileNotFoundError(f"no MLflow runs under {path}")
        return [_unit(item) for item in units]
    with open(path, encoding="utf-8") as handle:
        return [_unit(item) for item in _json_runs(json.load(handle))]


async def import_path(conn, project_id: str, path: str, prefix: str = "") -> dict:
    units = await asyncio.to_thread(read_source, path)
    total = {"runs": 0, "points": 0, "skipped": 0, "run_ids": [], "tags": {}}
    seen: dict[str, str] = {}
    used: dict[str, str] = {}
    for unit in units:
        base = unit["name"] or unit["run_id"][:12] or "mlflow"
        key = f"{prefix}{base}"
        prior = seen.get(unit["run_id"])
        if prior:
            key = prior
        elif used.get(key, unit["run_id"]) != unit["run_id"]:
            key = f"{key}-{unit['run_id'][:6]}"
        if unit["run_id"]:
            seen[unit["run_id"]] = key
        used.setdefault(key, unit["run_id"])
        config = dict(unit["params"])
        config["mlflow"] = {"run_id": unit["run_id"], "tags": unit["tags"]}
        run_id = await runs_store.upsert(
            conn, project_id, key, name=base,
            state=STATE.get(unit["status"].upper(), unit["status"].lower()),
            config=config, tags=sorted(unit["tags"]))
        points = list(_points(unit["metrics"]))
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