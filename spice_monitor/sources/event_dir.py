# SPDX-License-Identifier: AGPL-3.0-or-later

"""Watch a TensorBoard logdir without TensorFlow.

The convention is the one TensorBoard itself uses: the nearest directory that
contains an `events.out.tfevents.*` file is one run, and every event file in
that directory belongs to the same run. A directory named `rank0`, `rank1`
and so on is folded into its parent so a DDP job does not become N runs.

Each file keeps a byte offset in `event_files`. A record is only consumed
after its length and payload CRC32C both check out, so a file caught halfway
through a write is read again on the next scan instead of losing or
duplicating a point.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import struct
import time

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..store import metrics, runs
from ..store.db import row as as_row
from ..store.models import EventFile
from .tensorboard_import import _fields, _scalar_from_tensor

CRC32C_POLY = 0x82F63B78
MAX_RECORD = 64 << 20
RANK_RE = re.compile(r"^rank[_-]?\d+$", re.IGNORECASE)


def _table() -> list[int]:
    out = []
    for i in range(256):
        crc = i
        for _ in range(8):
            crc = (crc >> 1) ^ CRC32C_POLY if crc & 1 else crc >> 1
        out.append(crc)
    return out


_TABLE = _table()


def crc32c(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for byte in data:
        crc = _TABLE[(crc ^ byte) & 0xFF] ^ (crc >> 8)
    return crc ^ 0xFFFFFFFF


def masked_crc(data: bytes) -> int:
    crc = crc32c(data)
    return (((crc >> 15) | (crc << 17)) + 0xA282EAD8) & 0xFFFFFFFF


def iter_records(path: str, offset: int = 0, state: dict | None = None):
    """Yield complete TFRecord payloads, updating `state["offset"]` as it goes.

    `state["error"]` is set for a CRC mismatch or an implausible length. A
    short tail is not an error: it is a record still being written.
    """
    if state is None:
        state = {}
    state.setdefault("offset", offset)
    state.setdefault("error", "")
    pos = offset
    try:
        with open(path, "rb") as f:
            f.seek(pos)
            while True:
                start = pos
                head = f.read(8)
                if len(head) < 8:
                    return
                (length,) = struct.unpack("<Q", head)
                if length > MAX_RECORD:
                    state["error"] = f"record length {length} is implausible"
                    return
                length_crc = f.read(4)
                if len(length_crc) < 4:
                    return
                if struct.unpack("<I", length_crc)[0] != masked_crc(head):
                    state["error"] = f"length crc mismatch at byte {start}"
                    return
                data = f.read(length)
                data_crc = f.read(4)
                if len(data) < length or len(data_crc) < 4:
                    return              # partial record, retry next scan
                if struct.unpack("<I", data_crc)[0] != masked_crc(data):
                    state["error"] = f"payload crc mismatch at byte {start}"
                    return
                pos = start + 8 + 4 + length + 4
                state["offset"] = pos
                yield data
    except OSError as exc:
        state["error"] = str(exc)


def _plugin_content(metadata: bytes) -> bytes:
    for field, wire, value in _fields(metadata):
        if field != 1 or wire != 2:
            continue
        name, content = "", b""
        for pfield, pwire, pvalue in _fields(value):
            if pfield == 1 and pwire == 2:
                name = pvalue.decode("utf-8", "replace")
            elif pfield == 2 and pwire == 2:
                content = pvalue
        if name == "hparams":
            return content
    return b""


def _pb_value(buf: bytes):
    for field, wire, value in _fields(buf):
        if field == 1 and wire == 0:
            return None
        if field == 2 and wire == 1:
            return value
        if field == 3 and wire == 2:
            return value.decode("utf-8", "replace")
        if field == 4 and wire == 0:
            return bool(value)
    return None


def _session_hparams(buf: bytes) -> dict:
    out = {}
    for field, wire, value in _fields(buf):
        if field != 1 or wire != 2:
            continue
        key, val = "", None
        for mfield, mwire, mvalue in _fields(value):
            if mfield == 1 and mwire == 2:
                key = mvalue.decode("utf-8", "replace")
            elif mfield == 2 and mwire == 2:
                val = _pb_value(mvalue)
        if key and val is not None:
            out[key] = val
    return out


def _hparams(metadata: bytes) -> dict:
    content = _plugin_content(metadata)
    if not content:
        return {}
    for field, wire, value in _fields(content):
        if field == 3 and wire == 2:       # SessionStartInfo
            return _session_hparams(value)
    return {}


def parse_event(payload: bytes) -> dict:
    """The parts of one Event this monitor stores: scalars and hparams."""
    wall, step, summary = 0.0, 0, b""
    for field, wire, value in _fields(payload):
        if field == 1 and wire == 1:
            wall = float(value)
        elif field == 2 and wire == 0:
            step = int(value)
        elif field == 5 and wire == 2:
            summary = value

    scalars: list[tuple[str, float]] = []
    hparams: dict = {}
    for field, wire, value in _fields(summary):
        if field != 1 or wire != 2:
            continue
        tag, number, metadata = "", None, b""
        for vfield, vwire, vvalue in _fields(value):
            if vfield == 1 and vwire == 2:
                tag = vvalue.decode("utf-8", "replace")
            elif vfield == 2 and vwire == 5:
                number = vvalue
            elif vfield == 8 and vwire == 2:
                number = _scalar_from_tensor(vvalue)
            elif vfield == 9 and vwire == 2:
                metadata = vvalue
        if tag and number is not None:
            scalars.append((tag, float(number)))
        if metadata:
            hparams.update(_hparams(metadata))
    return {"wall": wall, "step": float(step), "scalars": scalars,
            "hparams": hparams}


def event_files(root: str) -> list[str]:
    found = []
    for directory, _, names in os.walk(root):
        for name in names:
            if name.startswith("events.out.tfevents"):
                found.append(os.path.join(directory, name))
    return sorted(found)


def _manifest(run_dir: str) -> dict:
    try:
        with open(os.path.join(run_dir, "run.json"), "r",
                  encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


class EventDirSource:
    """One project's view of a TensorBoard logdir."""

    def __init__(self, root: str, project_id: str, merge_ranks: bool = True):
        self.root = root
        self.project_id = project_id
        self.merge_ranks = merge_ranks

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

    async def _ingest_file(self, conn, run_id: str, path: str) -> dict:
        try:
            stat = await asyncio.to_thread(os.stat, path)
        except OSError as exc:
            return {"points": 0, "hparams": {}, "error": str(exc)}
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
            lambda: list(iter_records(path, start, state)))
        raw, hparams = [], {}
        for payload in payloads:
            event = parse_event(payload)
            for tag, value in event["scalars"]:
                raw.append((tag, event["step"], value,
                            event["wall"] or time.time()))
            if event["hparams"]:
                hparams.update(event["hparams"])
        counts = await metrics.counts_for(
            conn, run_id, [(tag, step) for tag, step, _, _ in raw])
        points = []
        for tag, step, value, wall in raw:
            attempt = counts.get((tag, step), 0)
            counts[(tag, step)] = attempt + 1
            points.append((tag, step, attempt, value, wall))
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
        return {"points": len(points), "hparams": hparams,
                "error": state.get("error", "")}

    def _group(self) -> dict[str, list[str]]:
        groups: dict[str, list[str]] = {}
        for path in event_files(self.root):
            groups.setdefault(self._run_dir(path), []).append(path)
        return groups

    async def scan(self, conn) -> dict:
        if not os.path.isdir(self.root):
            return {"runs": 0, "points": 0, "error": "directory missing"}
        groups = await asyncio.to_thread(self._group)

        total = {"runs": 0, "files": 0, "points": 0, "hparams": 0,
                 "errors": []}
        for run_dir, paths in sorted(groups.items()):
            key = self._run_key(run_dir)
            meta = await asyncio.to_thread(_manifest, run_dir)
            fields = {"name": str(meta.get("name") or key),
                      "adapter": "event-dir"}
            for name in ("state", "external_id", "notes"):
                if meta.get(name):
                    fields[name] = str(meta[name])
            if isinstance(meta.get("config"), dict):
                fields["config"] = meta["config"]
            if isinstance(meta.get("tags"), list):
                fields["tags"] = meta["tags"]
            run_id = await runs.upsert(conn, self.project_id, key, **fields)

            hparams: dict = {}
            for path in paths:
                out = await self._ingest_file(conn, run_id, path)
                total["files"] += 1
                total["points"] += out["points"]
                hparams.update(out["hparams"])
                if out["error"]:
                    total["errors"].append({"path": path,
                                            "error": out["error"]})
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