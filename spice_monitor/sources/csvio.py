# SPDX-License-Identifier: AGPL-3.0-or-later

"""CSV helpers shared by the directory watchers.

A source keeps per-file byte offsets, so a file is read once and only new
whole lines are ingested. Anything that does not parse is skipped rather than
counted as zero, because a blank cell in a training CSV means "not measured".

Reading and parsing run in a worker thread: a training log can be a few
hundred megabytes, and the watcher must not stall the server while it reads.
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import os
import time

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..store.db import row as as_row
from ..store.models import RunTable, Source


def tail_text(path: str, limit: int = 32 << 20) -> str:
    """The end of a log file, at most `limit` bytes."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - limit))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def read_header(path: str) -> list[str]:
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace",
                  newline="") as f:
            first = f.readline()
    except OSError:
        return []
    return [c.strip() for c in next(csv.reader([first]), [])]


def _read_new_lines(path: str, start: int) -> tuple[list[str], int, int, float] | None:
    """Blocking half of `new_lines`: the complete lines after `start`.

    A file that got shorter was rewritten, so reading restarts at zero.
    """
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    if size < start:
        start = 0
    with open(path, "rb") as f:
        f.seek(start)
        data = f.read()
    cut = data.rfind(b"\n")
    if cut < 0:
        return None
    chunk = data[:cut]
    offset = start + cut + 1
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = time.time()
    text = chunk.decode("utf-8-sig" if start == 0 else "utf-8", "replace")
    return text.split("\n"), offset, size, mtime


async def new_lines(conn, project_id: str, path: str) -> list[str]:
    """Complete lines after the stored offset, plus the new offset."""
    start = (await conn.execute(
        select(Source.offset).where(Source.path == path))).scalar_one_or_none()
    read = await asyncio.to_thread(_read_new_lines, path, int(start or 0))
    if read is None:
        return []
    lines, offset, size, mtime = read
    stmt = sqlite_insert(Source).values(
        path=path, project_id=project_id, offset=offset, size=size,
        mtime=mtime, updated_at=time.time())
    await conn.execute(stmt.on_conflict_do_update(
        index_elements=[Source.path],
        set_={"project_id": stmt.excluded.project_id,
              "offset": stmt.excluded.offset, "size": stmt.excluded.size,
              "mtime": stmt.excluded.mtime,
              "updated_at": stmt.excluded.updated_at}))
    return lines


def as_value(cell: str) -> float | None:
    try:
        v = float(cell)
    except (TypeError, ValueError):
        return None
    return None if v != v else v       # NaN means "not measured", not zero


def as_step(cell: str) -> float | None:
    try:
        return float(cell)
    except (TypeError, ValueError):
        return None


def _read_csv_table(path: str) -> tuple[list[str], list[list[str]], str] | None:
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return None
    digest = hashlib.sha256(raw).hexdigest()
    rows = list(csv.reader(raw.decode("utf-8-sig", "replace").splitlines()))
    if not rows:
        return None
    return rows[0], [r for r in rows[1:] if r], digest


async def ingest_table(conn, run_id: str, kind: str, path: str) -> bool:
    """Store a small CSV as rows. Returns True when it changed."""
    parsed = await asyncio.to_thread(_read_csv_table, path)
    if parsed is None:
        return False
    header, body, digest = parsed
    old = as_row(await conn.execute(
        select(RunTable.sha256).where(RunTable.run_id == run_id,
                                      RunTable.kind == kind)))
    if old and old["sha256"] == digest:
        return False
    stmt = sqlite_insert(RunTable).values(
        run_id=run_id, kind=kind, header=json.dumps(header),
        rows=json.dumps(body), nrows=len(body), sha256=digest,
        updated_at=time.time())
    await conn.execute(stmt.on_conflict_do_update(
        index_elements=[RunTable.run_id, RunTable.kind],
        set_={"header": stmt.excluded.header, "rows": stmt.excluded.rows,
              "nrows": stmt.excluded.nrows, "sha256": stmt.excluded.sha256,
              "updated_at": stmt.excluded.updated_at}))
    return True


async def table_rows(conn, run_id: str, kind: str) -> dict:
    found = as_row(await conn.execute(
        select(RunTable.header, RunTable.rows).where(
            RunTable.run_id == run_id, RunTable.kind == kind)))
    if not found:
        return {"header": [], "rows": []}
    return {"header": json.loads(found["header"]),
            "rows": json.loads(found["rows"])}