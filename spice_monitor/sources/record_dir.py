# SPDX-License-Identifier: AGPL-3.0-or-later

"""The scan loop shared by watchers that read framed records from a logdir.

TensorBoard and VisualDL share a layout: one directory per run, one file per
process, and a file that grows while the monitor reads it. They differ only
in framing and in the protobuf inside, so offset tracking, duplicate attempt
numbering, `run.json` metadata and the summary update live here once.

A subclass names the files it reads, yields complete records from a byte
offset, and parses one record into `{"scalars": [(tag, step, value, wall)],
"hparams": {...}, "name": ""}`. Only complete records are consumed, so a file
caught halfway through a write is read again on the next scan instead of
losing or duplicating a point.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..store import metrics, runs
from ..store.db import row as as_row
from ..store.models import EventFile

RANK_RE = re.compile(r"^rank[_-]?\d+$", re.IGNORECASE)


def manifest(run_dir: str) -> dict:
    """The optional `run.json` beside the record files."""
    try:
        with open(os.path.join(run_dir, "run.json"), "r",
                  encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


class RecordDirSource:
    """One project's view of a logdir laid out one directory per run."""

    adapter = ""

    def __init__(self, root: str, project_id: str, merge_ranks: bool = True):
        self.root = root
        self.project_id = project_id
        self.merge_ranks = merge_ranks

    # -------------------------------------------------------------- hooks
    def files(self, root: str) -> list[str]:
        raise NotImplementedError

    def records(self, path: str, start: int, state: dict):
        raise NotImplementedError

    def parse(self, payload: bytes) -> dict:
        raise NotImplementedError

    # ------------------------------------------------------------- layout
    def _run_dir(self, path: str) -> str:
        run_dir = os.path.dirname(path)
        if self.merge_ranks and RANK_RE.match(os.path.basename(run_dir)):
            parent = os.path.dirname(run_dir)
            if os.path.commonpath([os.path.abspath(parent),
                                   os.path.abspath(self.root)]) == \
                    os.path.abspath(self.root):
                return parent
        return run_dir

    def _run_key(self, run_dir: str) -> str:
        rel = os.path.relpath(run_dir, self.root)
        if rel == ".":
            return os.path.basename(os.path.abspath(self.root)) or "run"
        return rel.replace(os.sep, "/")

    def _state(self, meta: dict, paths: list[str], has_points: bool) -> str:
        if meta.get("state"):
            return str(meta["state"])
        newest = 0.0
        for path in paths:
            try:
                newest = max(newest, os.path.getmtime(path))
            except OSError:
                pass
        if newest and time.time() - newest < 900:
            return "running"
        return "idle" if has_points else "queued"

    def _group(self) -> dict[str, list[str]]:
        groups: dict[str, list[str]] = {}
        for path in self.files(self.root):
            groups.setdefault(self._run_dir(path), []).append(path)
        return groups

    # ------------------------------------------------------------- ingest
    async def _ingest_file(self, conn, run_id: str, path: str) -> dict:
        try:
            stat = await asyncio.to_thread(os.stat, path)
        except OSError as exc:
            return {"points": 0, "hparams": {}, "name": "", "error": str(exc)}
        tracked = as_row(await conn.execute(
            select(EventFile.offset, EventFile.inode).where(
                EventFile.path == path)))
        start = int(tracked["offset"]) if tracked else 0
        inode = getattr(stat, "st_ino", None)
        rotated = bool(tracked and tracked["inode"] and inode
                       and tracked["inode"] != inode)
        if tracked and (stat.st_size < start or rotated):
            start = 0
        state = {"offset": start, "error": ""}
        payloads = await asyncio.to_thread(
            lambda: list(self.records(path, start, state)))
        raw, hparams, name = [], {}, ""
        for payload in payloads:
            parsed = self.parse(payload)
            name = parsed.get("name") or name
            hparams.update(parsed.get("hparams") or {})
            raw.extend(parsed.get("scalars") or [])
        counts = await metrics.counts_for(
            conn, run_id, [(tag, step) for tag, step, _, _ in raw])
        points = []
        for tag, step, value, wall in raw:
            attempt = counts.get((tag, step), 0)
            counts[(tag, step)] = attempt + 1
            points.append((tag, step, attempt, value, wall or time.time()))
        if points:
            await metrics.log_points(conn, run_id, points)
        now = time.time()
        stmt = sqlite_insert(EventFile).values(
            path=path, project_id=self.project_id, run_id=run_id,
            offset=int(state["offset"]), size=stat.st_size,
            mtime=stat.st_mtime, inode=inode, updated_at=now)
        await conn.execute(stmt.on_conflict_do_update(
            index_elements=[EventFile.path],
            set_={"project_id": stmt.excluded.project_id,
                  "run_id": stmt.excluded.run_id,
                  "offset": stmt.excluded.offset, "size": stmt.excluded.size,
                  "mtime": stmt.excluded.mtime,
                  "inode": stmt.excluded.inode,
                  "updated_at": stmt.excluded.updated_at}))
        return {"points": len(points), "hparams": hparams, "name": name,
                "error": state.get("error", "")}

    async def scan(self, conn) -> dict:
        if not os.path.isdir(self.root):
            return {"runs": 0, "points": 0, "error": "directory missing"}
        groups = await asyncio.to_thread(self._group)

        total = {"runs": 0, "files": 0, "points": 0, "hparams": 0,
                 "errors": []}
        for run_dir, paths in sorted(groups.items()):
            key = self._run_key(run_dir)
            meta = await asyncio.to_thread(manifest, run_dir)
            fields = {"name": str(meta.get("name") or key),
                      "adapter": self.adapter}
            for name in ("state", "external_id", "notes"):
                if meta.get(name):
                    fields[name] = str(meta[name])
            if isinstance(meta.get("config"), dict):
                fields["config"] = meta["config"]
            if isinstance(meta.get("tags"), list):
                fields["tags"] = meta["tags"]
            run_id = await runs.upsert(conn, self.project_id, key, **fields)

            display_name = ""
            hparams: dict = {}
            for path in paths:
                out = await self._ingest_file(conn, run_id, path)
                display_name = out["name"] or display_name
                hparams.update(out["hparams"])
                total["files"] += 1
                total["points"] += out["points"]
                if out["error"]:
                    total["errors"].append({"path": path,
                                            "error": out["error"]})
            # VisualDL stores a display name inside the log, so the row is
            # created under the directory key first and renamed once the
            # record has been read. `run.json` wins over what the writer said.
            if display_name and not meta.get("name"):
                await runs.upsert(conn, self.project_id, key,
                                  name=display_name)

            if hparams:
                total["hparams"] += len(hparams)
                current = await runs.get(conn, run_id) or {}
                config = dict(current.get("config") or {})
                config.update(hparams)
                await runs.upsert(conn, self.project_id, key, config=config)

            last = await metrics.last_values(conn, run_id)
            top = await metrics.max_step(conn, run_id)
            summary = {name: value for name, (_, value) in last.items()}
            summary["steps"] = int(top) + 1 if top is not None else 0
            summary["tags"] = len(last)
            if isinstance(meta.get("summary"), dict):
                summary.update(meta["summary"])
            state = self._state(meta, paths, bool(last))
            now = time.time()
            await runs.upsert(conn, self.project_id, key, summary=summary,
                              state=state,
                              heartbeat_at=now if state == "running" else None)
            total["runs"] += 1
        await conn.commit()
        return total

    def log_tail(self, name: str, tag: str, lines: int = 200) -> str:
        if not tag:
            return ""
        run_dir = os.path.join(self.root, tag)
        candidates = [os.path.join(run_dir, f"{name}.log"),
                      os.path.join(run_dir, "train.log"),
                      os.path.join(run_dir, "run.log")]
        path = next((p for p in candidates if os.path.isfile(p)), "")
        if not path:
            return ""
        try:
            with open(path, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - (1 << 20)))
                text = f.read().decode("utf-8", "replace")
        except OSError:
            return ""
        return "\n".join(text.splitlines()[-lines:])
