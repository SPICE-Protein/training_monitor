# SPDX-License-Identifier: AGPL-3.0-or-later

"""Watch a directory of run folders with a plain CSV convention.

No trainer-specific layout is assumed. Every immediate subdirectory is one
run. Inside it:

    metrics.csv     one row per step. The step column may be called step, ep,
                    epoch, iteration, iter or global_step; every other column
                    is a metric. A long `step,key,value` header also works.
    *.csv           any other CSV is stored as a table under its file stem,
                    so a `coverage.csv` shows up as the coverage table.
    run.json        optional {"name", "state", "summary"} for display state
                    and extra summary fields.
    *.log           tail read by the log panel; <run>/train.log is the default.

Reads are incremental per file, so appending to metrics.csv is enough for a
new point to appear.
"""
from __future__ import annotations

import asyncio
import csv
import json
import os
import time

from sqlalchemy import func, select

from ..store import metrics, runs
from ..store.models import Metric
from . import csvio

STEP_COLUMNS = ("step", "ep", "epoch", "iteration", "iter", "global_step")
KEY_COLUMNS = ("key", "metric", "name")
VALUE_COLUMNS = ("value", "val")


def _index_of(header: list[str], names: tuple[str, ...]) -> int:
    lower = [h.strip().lower() for h in header]
    for name in names:
        if name in lower:
            return lower.index(name)
    return -1


def _long_layout(header: list[str]) -> bool:
    step = _index_of(header, STEP_COLUMNS)
    return (step >= 0 and _index_of(header, KEY_COLUMNS) >= 0
            and _index_of(header, VALUE_COLUMNS) >= 0)


async def ingest_metrics(conn, project_id: str, run_id: str, path: str) -> int:
    """Append the new lines of one metrics CSV."""
    header = await asyncio.to_thread(csvio.read_header, path)
    if not header:
        return 0
    lines = await csvio.new_lines(conn, project_id, path)
    if not lines:
        return 0

    step_i = _index_of(header, STEP_COLUMNS)
    long = _long_layout(header)
    if step_i < 0:
        if long:
            return 0
        step_i = 0                       # first column holds the step
    key_i = _index_of(header, KEY_COLUMNS)
    val_i = _index_of(header, VALUE_COLUMNS)

    now = time.time()
    raw = []
    for line in lines:
        line = line.strip("﻿")
        if not line:
            continue
        row = next(csv.reader([line]), [])
        if len(row) <= step_i:
            continue
        step = csvio.as_step(row[step_i])
        if step is None:
            continue

        def take(key: str, cell: str) -> None:
            value = csvio.as_value(cell)
            if key and value is not None:
                raw.append((key, step, value))

        if long:
            if len(row) <= max(key_i, val_i):
                continue
            take(row[key_i].strip(), row[val_i])
        else:
            for i, name in enumerate(header):
                if i == step_i or i >= len(row):
                    continue
                take(name.strip(), row[i])

    counts = await metrics.counts_for(
        conn, run_id, [(key, step) for key, step, _ in raw])
    points = []
    for key, step, value in raw:
        attempt = counts.get((key, step), 0)
        counts[(key, step)] = attempt + 1
        points.append((key, step, attempt, value, now))
    return await metrics.log_points(conn, run_id, points)


def _state(run_dir: str, meta: dict, names: list[str]) -> str:
    if meta.get("state"):
        return str(meta["state"])
    newest = 0.0
    for name in names:
        if not name.endswith((".csv", ".log")):
            continue
        try:
            newest = max(newest, os.path.getmtime(os.path.join(run_dir, name)))
        except OSError:
            pass
    if not newest:
        return "queued"
    return "running" if time.time() - newest < 900 else "idle"


class CsvDirSource:
    """One project's view of a directory of run folders."""

    def __init__(self, root: str, project_id: str, metrics_name: str = "metrics.csv"):
        self.root = root
        self.project_id = project_id
        self.metrics_name = metrics_name

    def _entries(self) -> list[dict]:
        """Everything the scan needs from disk, gathered off the event loop."""
        out = []
        for tag in sorted(os.listdir(self.root)):
            if tag.startswith("."):
                continue
            run_dir = os.path.join(self.root, tag)
            if not os.path.isdir(run_dir):
                continue
            try:
                names = [n for n in os.listdir(run_dir) if n.endswith(".csv")]
            except OSError:
                continue
            others = [n for n in names if n != self.metrics_name]
            metrics_path = os.path.join(run_dir, self.metrics_name)
            if not os.path.isfile(metrics_path) and not others:
                continue
            meta = {}
            try:
                with open(os.path.join(run_dir, "run.json"), "r",
                          encoding="utf-8") as f:
                    data = json.load(f)
                meta = data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                meta = {}
            all_names = []
            try:
                all_names = os.listdir(run_dir)
            except OSError:
                pass
            out.append({"tag": tag, "dir": run_dir, "metrics": metrics_path,
                        "others": others, "meta": meta,
                        "state": _state(run_dir, meta, all_names)})
        return out

    async def _summary(self, conn, run_id: str, meta: dict) -> dict:
        last = await metrics.last_values(conn, run_id)
        steps = (await conn.execute(
            select(func.count(Metric.step.distinct())).where(
                Metric.run_id == run_id))).scalar()
        out: dict = {key: value for key, (_, value) in last.items()}
        out["steps"] = int(steps or 0)
        extra = meta.get("summary")
        if isinstance(extra, dict):
            out.update(extra)
        return out

    async def scan(self, conn) -> dict:
        if not os.path.isdir(self.root):
            return {"runs": 0, "points": 0, "error": "directory missing"}
        entries = await asyncio.to_thread(self._entries)
        written = 0
        for entry in entries:
            meta = entry["meta"]
            run_id = await runs.upsert(
                conn, self.project_id, entry["tag"],
                name=str(meta.get("name") or entry["tag"]), adapter="csv-dir")
            if os.path.isfile(entry["metrics"]):
                written += await ingest_metrics(conn, self.project_id, run_id,
                                                entry["metrics"])
            for name in entry["others"]:
                await csvio.ingest_table(
                    conn, run_id, os.path.splitext(name)[0],
                    os.path.join(entry["dir"], name))
            await runs.upsert(conn, self.project_id, entry["tag"],
                              summary=await self._summary(conn, run_id, meta),
                              state=entry["state"])
        await conn.commit()
        return {"runs": len(entries), "points": written}

    def log_tail(self, name: str, tag: str, lines: int = 200) -> str:
        if not tag:
            return ""
        run_dir = os.path.join(self.root, tag)
        candidates = [os.path.join(run_dir, f"{name}.log"),
                      os.path.join(run_dir, "train.log"),
                      os.path.join(self.root, f"{name}.log")]
        path = next((p for p in candidates if os.path.isfile(p)), "")
        if not path:
            return ""
        text = csvio.tail_text(path)
        return "\n".join(text.splitlines()[-lines:])