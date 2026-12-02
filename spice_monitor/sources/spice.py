# SPDX-License-Identifier: AGPL-3.0-or-later

"""Watch a SPICE post-train build directory and ingest it.

The training pipeline writes CSV and JSON into `build/kaggle_posttrain/state/`
and the supervisor appends to `supervisor.log`. Reading those files is the
zero-change integration: the training code keeps writing what it already
writes, and the monitor picks the rows up incrementally.

Incremental reading is tracked per file in the `sources` table by byte offset.
A row that appears twice in one file (an episode re-run) becomes two metric
rows distinguished by `attempt`.
"""
from __future__ import annotations

import asyncio
import csv
import json
import os
import re
import time

from ..store import metrics, runs
from .csvio import (
    as_step as _as_step,
    as_value as _as_value,
    ingest_table,
    new_lines as _new_lines,
    read_header as _read_header,
    table_rows,
    tail_text,
)

PROJECT_KIND = "spice-posttrain"
TAG_RE = re.compile(r"^[a-z0-9]{4}$")
START_RE = re.compile(r"supervisor start: proteins=\[([^\]]*)\]")
TABLE_FILES = {"coverage": "coverage.csv", "pathb": "pathb_candidates.csv"}


def launched_proteins(log_path: str) -> list[str]:
    """The supervisor's protein order, from its most recent start banner."""
    for line in reversed(tail_text(log_path).splitlines()):
        m = START_RE.search(line)
        if not m:
            continue
        tags = [t.strip().strip("'\"").lower()
                for t in m.group(1).split(",") if t.strip()]
        return [t for t in tags if TAG_RE.match(t)]
    return []


async def ingest_metrics(conn, project_id: str, run_id: str, path: str) -> int:
    header = await asyncio.to_thread(_read_header, path)
    if "ep" not in header:
        return 0
    lines = await _new_lines(conn, project_id, path)
    if not lines:
        return 0
    ep_i = header.index("ep")
    now = time.time()
    raw = []
    for line in lines:
        line = line.strip("﻿")
        if not line:
            continue
        row = next(csv.reader([line]), [])
        if len(row) <= ep_i:
            continue
        step = _as_step(row[ep_i])
        if step is None:
            continue
        for i, key in enumerate(header):
            if i == ep_i or i >= len(row):
                continue
            value = _as_value(row[i])
            if value is None and not row[i].strip():
                continue          # blank cell: the column never ran
            raw.append((key, step, value))

    counts = await metrics.counts_for(
        conn, run_id, [(key, step) for key, step, _ in raw])
    points = []
    for key, step, value in raw:
        attempt = counts.get((key, step), 0)
        counts[(key, step)] = attempt + 1
        points.append((key, step, attempt, value, now))
    return await metrics.log_points(conn, run_id, points)


def dedup_pathb(header: list[str], rows: list[list[str]]) -> list[list[str]]:
    """One candidate per (episode, mutation); a re-logged candidate keeps the
    later row. Without the tag column an episode is as far as the key goes, so
    a row too short to carry a mutation is kept under a positional key."""
    if not header or "ep" not in header or "mutations" not in header:
        return rows
    ie, im = header.index("ep"), header.index("mutations")
    seen: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        if len(row) > max(ie, im):
            seen[(row[ie], row[im])] = row
        else:
            seen[(str(len(seen)), "")] = row
    return list(seen.values())


def _count(pattern: str, directory: str) -> tuple[int, int]:
    if not os.path.isdir(directory):
        return 0, 0
    rx = re.compile(pattern)
    count, highest = 0, 0
    for name in os.listdir(directory):
        m = rx.match(name)
        if not m:
            continue
        count += 1
        highest = max(highest, int(m.group(1)) + 1)
    return count, highest


class SpiceSource:
    """One project's view of a build directory."""

    def __init__(self, build_dir: str, project_id: str):
        self.build = build_dir
        self.project_id = project_id
        self.state = os.path.join(build_dir, "state")
        self.runs = os.path.join(self.state, "runs", "posttrain")
        self.ckpt = os.path.join(self.state, "checkpoints", "posttrain")
        self.pseudo = os.path.join(self.state, "data", "pseudo_labels")
        self.log = os.path.join(build_dir, "supervisor.log")

    def _job(self) -> dict:
        try:
            with open(os.path.join(self.state, "job.json"),
                      "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _tag_list(self) -> list[str]:
        queue = launched_proteins(self.log)
        found = (sorted(d for d in os.listdir(self.runs) if TAG_RE.match(d))
                 if os.path.isdir(self.runs) else [])
        return list(dict.fromkeys(queue + found))

    async def scan(self, conn) -> dict:
        job = await asyncio.to_thread(self._job)
        tags = await asyncio.to_thread(self._tag_list)
        max_ep = int(job.get("max_episodes") or 40)
        current = str(job.get("tag", "")).lower()
        written = 0
        for tag in tags:
            written += await self._scan_tag(conn, tag, max_ep, current)
        await conn.commit()
        return {"runs": len(tags), "points": written}

    async def _scan_tag(self, conn, tag: str, max_ep: int, current: str) -> int:
        run_dir = os.path.join(self.runs, tag)
        run_id = await runs.upsert(conn, self.project_id, tag, name=tag.upper(),
                                   adapter="spice-state")
        written = 0
        mpath = os.path.join(run_dir, "metrics.csv")
        if os.path.isfile(mpath):
            written += await ingest_metrics(conn, self.project_id, run_id, mpath)
        for kind, name in TABLE_FILES.items():
            for candidate in (os.path.join(run_dir, name),
                              os.path.join(self.runs, name)):
                if os.path.isfile(candidate):
                    await ingest_table(conn, run_id, kind, candidate)
                    break
        summary = await self._summary(conn, run_id, tag, max_ep, current)
        await runs.upsert(conn, self.project_id, tag,
                          summary=summary, state=summary["status"])
        return written

    async def _summary(self, conn, run_id: str, tag: str, max_ep: int,
                       current: str) -> dict:
        last = await metrics.last_values(conn, run_id)
        top = await metrics.max_step(conn, run_id)
        episodes = int(top) + 1 if top is not None else 0
        files, ck_ep = await asyncio.to_thread(
            _count, rf"^model_{tag}_ep(\d+)\.weights\.h5", self.ckpt)
        pseudo_n, _ = await asyncio.to_thread(
            _count, rf"^pseudo_{tag}_ep(\d+)", self.pseudo)
        pathb_table = await table_rows(conn, run_id, "pathb")
        pathb = dedup_pathb(pathb_table["header"], pathb_table["rows"])
        best = await metrics.best(conn, run_id, "b_q_mean")
        q_last = await metrics.last_measured(conn, run_id, "b_q_mean")
        fit = await metrics.last_measured(conn, run_id, "fit_best")
        # The latest row may carry NaN for a column the episode never measured,
        # and NaN is stored as a NULL value rather than as a number.
        survivors = last.get("n_survivors")
        survivor_count = None
        if survivors and survivors[1] is not None:
            try:
                survivor_count = int(survivors[1])
            except (TypeError, ValueError):
                survivor_count = None
        if episodes and episodes >= max_ep:
            state = "done"
        elif tag == current:
            state = "running"
        elif episodes or ck_ep or pseudo_n:
            state = "partial"
        else:
            state = "queued"
        return {
            "episodes": max(episodes, ck_ep),
            "max_episodes": max_ep,
            "complete": bool(max(episodes, ck_ep) >= max_ep),
            "status": state,
            "last_q": q_last[1] if q_last else None,
            "best_q": best,
            "last_survivors": survivor_count,
            "last_fit": fit[1] if fit else None,
            "last_env": {k: (last.get(f"env_{k}") or (None, None))[1]
                         for k in ("ph", "temp", "ionic")},
            "pathb_n": len(pathb),
            "pseudo_n": pseudo_n,
            "checkpoint_n": files,
            "checkpoint_ep": ck_ep,
            "has_log": os.path.isfile(os.path.join(self.runs, tag, "train.log")),
        }

    def log_tail(self, name: str, tag: str, lines: int = 200) -> str:
        if name == "supervisor":
            path = self.log
        elif name == "train":
            path = os.path.join(self.runs, tag, "train.log")
        else:
            return ""
        text = tail_text(path)
        return "\n".join(text.splitlines()[-lines:])
