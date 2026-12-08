# SPDX-License-Identifier: AGPL-3.0-or-later

"""Lightweight 5-field cron matcher and scheduler for flows."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time

from sqlalchemy import select

from ...store import flows as flows_store
from ...store import projects as projects_store
from ...store.db import connect
from ...store.models import Flow
from .runtime import FlowError, run_graph

log = logging.getLogger("spice_monitor.cron")


def _field_matches(expr: str, value: int, lo: int, hi: int) -> bool:
    for part in expr.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            base, _, step_s = part.partition("/")
            if not step_s.isdigit() or int(step_s) <= 0:
                return False
            step = int(step_s)
        else:
            base = part
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a, _, b = base.partition("-")
            if not (a.isdigit() and b.isdigit()):
                return False
            start, end = int(a), int(b)
        elif base.isdigit():
            v = int(base)
            if step == 1:
                if value == v:
                    return True
                continue
            start, end = v, hi
        else:
            return False
        if start <= value <= end and (value - start) % step == 0:
            return True
    return False


def cron_matches(expr: str, when: dt.datetime | None = None) -> bool:
    """Return True if 5-field cron `expr` matches `when` (UTC)."""
    fields = (expr or "").split()
    if len(fields) != 5:
        return False
    now = when or dt.datetime.now(dt.timezone.utc)
    # Python weekday(): Monday=0..Sunday=6 -> cron: Sunday=0..Saturday=6
    cron_dow = (now.weekday() + 1) % 7
    return (
        _field_matches(fields[0], now.minute, 0, 59)
        and _field_matches(fields[1], now.hour, 0, 23)
        and _field_matches(fields[2], now.day, 1, 31)
        and _field_matches(fields[3], now.month, 1, 12)
        and _field_matches(fields[4], cron_dow, 0, 6)
    )


class CronScheduler:
    """Check enabled `cron` flows once per minute."""

    def __init__(self, db_path: str, interval: float = 60.0):
        self.db_path = db_path
        self.interval = interval
        self._last_minute = ""

    async def tick(self, when: dt.datetime | None = None) -> int:
        now = when or dt.datetime.now(dt.timezone.utc)
        minute_key = now.strftime("%Y-%m-%d %H:%M")
        if minute_key == self._last_minute:
            return 0
        self._last_minute = minute_key
        ran = 0
        async with connect(self.db_path) as conn:
            flow_rows = (await conn.execute(select(Flow))).scalars().all()
            for row in flow_rows:
                flow = await flows_store.get(conn, row.project_id, row.id)
                if not flow:
                    continue
                doc = flow.get("doc") or {}
                if doc.get("trigger") != "cron" or not doc.get("enabled", True):
                    continue
                expr = str(doc.get("cron") or doc.get("condition") or "").strip()
                if not cron_matches(expr, now):
                    continue
                project = await projects_store.get(conn, flow["project_id"])
                if not project:
                    continue
                ctx = {
                    "trigger": "cron", "cron": expr,
                    "project": project["id"],
                    "utc_minute": minute_key,
                }
                started = time.time()
                try:
                    decision = run_graph(doc, dict(ctx))
                    await flows_store.create_run(
                        conn, flow["id"], project["id"], "cron",
                        ctx, decision, "succeeded", started, time.time())
                    ran += 1
                except (FlowError, ValueError) as exc:
                    await flows_store.create_run(
                        conn, flow["id"], project["id"], "cron",
                        ctx, {}, "failed", started, time.time(),
                        str(exc)[:2000])
            await conn.commit()
        return ran

    async def run_forever(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("cron tick failed: %s", exc)
            await asyncio.sleep(self.interval)
