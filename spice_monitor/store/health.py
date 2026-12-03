# SPDX-License-Identifier: AGPL-3.0-or-later

"""Run health findings: what is open now and what was already fixed.

One row per (run, kind). Raising an open kind twice keeps the first row and
only moves `last_seen`, so a stalled run alerts once instead of every tick.
Resolving sets `state` to `resolved`; a later recurrence reopens the row and
lets it alert again.
"""
from __future__ import annotations

import time
import uuid

from sqlalchemy import select, update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import row as as_row, rows as as_rows, select_rows
from .models import RunHealth

KINDS = ("stalled", "diverged", "nan")


async def for_run(conn, run_id: str, open_only: bool = False) -> list[dict]:
    stmt = (select_rows(RunHealth).where(RunHealth.run_id == run_id)
            .order_by(RunHealth.state, RunHealth.last_seen.desc()))
    if open_only:
        stmt = stmt.where(RunHealth.state == "open")
    return as_rows(await conn.execute(stmt))


async def open_for(conn, run_id: str) -> dict[str, dict]:
    """The open findings for a run, keyed by kind."""
    return {item["kind"]: item for item in await for_run(conn, run_id, True)}


async def record(conn, project_id: str, run_id: str, kind: str,
                 detail: str) -> tuple[dict, bool]:
    """Open or refresh a finding. Returns (row, newly opened)."""
    now = time.time()
    existing = as_row(await conn.execute(
        select_rows(RunHealth).where(RunHealth.run_id == run_id,
                                     RunHealth.kind == kind)))
    if existing is None:
        await conn.execute(sqlite_insert(RunHealth).values(
            id=uuid.uuid4().hex, project_id=project_id, run_id=run_id,
            kind=kind, state="open",
            detail=detail, first_seen=now, last_seen=now))
        created = True
    else:
        created = existing["state"] != "open"
        values: dict = {"state": "open", "detail": detail, "last_seen": now}
        if created:
            values.update(first_seen=now, notified_at=None)
        await conn.execute(sql_update(RunHealth).where(
            RunHealth.run_id == run_id, RunHealth.kind == kind).values(**values))
    await conn.flush()
    current = as_row(await conn.execute(
        select_rows(RunHealth).where(RunHealth.run_id == run_id,
                                     RunHealth.kind == kind)))
    return current, created


async def resolve(conn, run_id: str, kind: str) -> bool:
    """Close an open finding. Returns True when one was actually open."""
    result = await conn.execute(sql_update(RunHealth).where(
        RunHealth.run_id == run_id, RunHealth.kind == kind,
        RunHealth.state == "open").values(state="resolved", last_seen=time.time()))
    return bool(result.rowcount)


async def mark_notified(conn, finding_id: str) -> None:
    await conn.execute(sql_update(RunHealth).where(
        RunHealth.id == finding_id).values(notified_at=time.time()))
