# SPDX-License-Identifier: AGPL-3.0-or-later

"""Import scalars from VisualDL log files.

The framing and the record decoder live in `visualdl_dir`; this module only
maps them onto a run. Re-importing the same file skips the points already
stored, so a directory imported twice does not inflate a series. Hparams
written with `LogWriter.add_hparams` are merged into the run config.
"""
from __future__ import annotations

import asyncio
import os
import time

from ..store import metrics, runs as runs_store
from .visualdl_dir import iter_records, parse_record, vdl_files


def records(path: str):
    """Every scalar in one log file, plus the file's name and hparams."""
    found, hparams, name = [], {}, ""
    for payload in iter_records(path):
        parsed = parse_record(payload)
        found.extend(parsed["scalars"])
        hparams.update(parsed["hparams"])
        name = parsed["name"] or name
    return found, hparams, name


async def import_file(conn, project_id: str, run_key: str, path: str) -> dict:
    found, hparams, display_name = await asyncio.to_thread(records, path)
    run_id = await runs_store.upsert(
        conn, project_id, run_key, **({"name": display_name}
                                      if display_name else {}))
    counts, points, skipped = {}, [], 0
    existing = await metrics.measured_for(
        conn, run_id, [(tag, step) for tag, step, _, _ in found])
    for tag, step, value, wall in found:
        if (tag, step, value) in existing:
            # Re-importing the same log must not inflate the series.
            skipped += 1
            continue
        key = (tag, step)
        attempt = counts.get(key, 0)
        counts[key] = attempt + 1
        existing.add((tag, step, value))
        points.append((tag, step, attempt, value, wall or time.time()))
    if hparams:
        current = await runs_store.get(conn, run_id) or {}
        config = dict(current.get("config") or {})
        config.update(hparams)
        await runs_store.upsert(conn, project_id, run_key, config=config)
    if points:
        await metrics.log_points(conn, run_id, points)
        await runs_store.touch(conn, run_id)
    await conn.commit()
    tags = {}
    for tag, *_ in points:
        tags[tag] = tags.get(tag, 0) + 1
    return {"run_id": run_id, "points": len(points), "skipped": skipped,
            "tags": tags}


async def import_path(conn, project_id: str, run_key: str, path: str) -> dict:
    """Import one VisualDL log, or every `vdlrecords` file under a folder."""
    if os.path.isdir(path):
        files = sorted(vdl_files(path))
    else:
        files = [path]
    total = {"files": 0, "points": 0, "skipped": 0, "tags": {}, "run_id": ""}
    for file in files:
        out = await import_file(conn, project_id, run_key, file)
        total["files"] += 1
        total["points"] += out["points"]
        total["skipped"] += out["skipped"]
        total["run_id"] = out["run_id"]
        for tag, n in out["tags"].items():
            total["tags"][tag] = total["tags"].get(tag, 0) + n
    if not files:
        raise FileNotFoundError(f"no vdlrecords files under {path}")
    return total
