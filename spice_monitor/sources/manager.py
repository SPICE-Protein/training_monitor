# SPDX-License-Identifier: AGPL-3.0-or-later

"""Pick the directory watcher a project configured, and run them all."""
from __future__ import annotations

import asyncio
import json
import os

from sqlalchemy import select

from ..store.db import connect
from ..store.models import Project
from .csv_dir import CsvDirSource
from .event_dir import EventDirSource
from .spice import SpiceSource


def source_for(project_id: str, config: dict | str | None):
    """The watcher for one project's `source` config, or None for push-only."""
    if isinstance(config, str):
        try:
            config = json.loads(config or "{}")
        except ValueError:
            return None
    src = (config or {}).get("source") or {}
    kind = src.get("type")
    if kind == "spice-state" and src.get("build_dir"):
        return SpiceSource(str(src["build_dir"]), project_id)
    if kind == "csv-dir" and src.get("dir"):
        return CsvDirSource(str(src["dir"]), project_id,
                            str(src.get("metrics") or "metrics.csv"))
    if kind in ("event-dir", "event-logdir", "tensorboard-dir") and src.get("dir"):
        return EventDirSource(str(src["dir"]), project_id,
                              bool(src.get("merge_ranks", True)))
    return None


class SourceManager:
    """Scans every project that watches a directory, on one task."""

    def __init__(self, db_path: str, interval: float = 15.0):
        self.db_path = db_path
        self.interval = interval
        self._stop: asyncio.Event | None = None
        self.last = {}

    async def scan_all(self, conn) -> dict:
        out = {}
        result = await conn.execute(
            select(Project.id, Project.config).where(Project.archived == 0))
        for row in result.all():
            source = source_for(row.id, row.config)
            if source is None:
                continue
            root = getattr(source, "build", None) or getattr(source, "root", "")
            if root and not os.path.isdir(root):
                out[row.id] = {"error": f"watched directory missing: {root}"}
                continue
            try:
                out[row.id] = await source.scan(conn)
            except Exception as exc:  # noqa: BLE001 - one bad project must not stop the rest
                await conn.rollback()
                out[row.id] = {"error": str(exc)}
        self.last = out
        return out

    async def run_forever(self) -> None:
        self._stop = asyncio.Event()
        while not self._stop.is_set():
            try:
                async with connect(self.db_path) as conn:
                    await self.scan_all(conn)
            except Exception:  # noqa: BLE001 - keep the loop alive
                pass
            try:
                await asyncio.wait_for(self._stop.wait(), self.interval)
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()