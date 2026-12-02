# SPDX-License-Identifier: AGPL-3.0-or-later

"""Read scalar summaries out of TensorBoard event files.

The file format is TFRecord: an 8 byte little-endian length, a masked crc,
the payload, then the payload crc. The payload is a serialized `Event`
protobuf. Only three fields matter here, so this module carries a small
wire-format reader instead of depending on TensorFlow or the tensorboard
package:

    Event   wall_time = 1 (double), step = 2 (varint), summary = 5 (message)
    Summary value = 1 (repeated message)
    Value   tag = 1 (string), simple_value = 2 (float), tensor = 8 (message)
    Tensor  dtype = 1 (varint), tensor_content = 4 (bytes), float_val = 5 (float)

`simple_value` is what tf1 writes; tf2 writes a float scalar tensor instead.
Histograms, images and audio are skipped: they have no metric series here.
"""
from __future__ import annotations

import asyncio
import struct
import time

from ..store import metrics, runs as runs_store

DT_FLOAT = 1
DT_DOUBLE = 2


# ------------------------------------------------------------ protobuf wire
def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        if pos >= len(buf):
            raise ValueError("truncated varint")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def _fields(buf: bytes):
    """Yield (field number, wire type, value) for one message."""
    pos = 0
    while pos < len(buf):
        key, pos = _varint(buf, pos)
        field, wire = key >> 3, key & 7
        if wire == 0:
            value, pos = _varint(buf, pos)
        elif wire == 1:
            if pos + 8 > len(buf):
                return
            value = struct.unpack_from("<d", buf, pos)[0]
            pos += 8
        elif wire == 2:
            length, pos = _varint(buf, pos)
            if pos + length > len(buf):
                return
            value = buf[pos:pos + length]
            pos += length
        elif wire == 5:
            if pos + 4 > len(buf):
                return
            value = struct.unpack_from("<f", buf, pos)[0]
            pos += 4
        else:  # groups, unknown: stop on this message rather than guess
            return
        yield field, wire, value


# ----------------------------------------------------------------- records
def _records(path: str):
    with open(path, "rb") as f:
        while True:
            head = f.read(8)
            if len(head) < 8:
                return
            (length,) = struct.unpack("<Q", head)
            if f.read(4) == b"":  # length crc
                return
            data = f.read(length)
            f.read(4)  # data crc
            if len(data) < length:
                return
            yield data


def _scalar_from_tensor(buf: bytes) -> float | None:
    dtype, content, floats, doubles = None, b"", [], []
    for field, wire, value in _fields(buf):
        if field == 1 and wire == 0:
            dtype = value
        elif field == 4 and wire == 2:
            content = value
        elif field == 5 and wire == 5:
            floats.append(value)
        elif field == 6 and wire == 1:
            doubles.append(value)
    if dtype is not None and dtype not in (DT_FLOAT, DT_DOUBLE):
        return None
    if dtype == DT_DOUBLE and len(content) >= 8:
        return struct.unpack_from("<d", content, 0)[0]
    if len(content) >= 4:
        return struct.unpack_from("<f", content, 0)[0]
    if doubles:
        return doubles[0]
    return floats[0] if floats else None


def scalars(path: str):
    """Yield (tag, step, wall, value) for every scalar in one event file."""
    for payload in _records(path):
        wall, step, summary = 0.0, 0, b""
        for field, wire, value in _fields(payload):
            if field == 1 and wire == 1:
                wall = value
            elif field == 2 and wire == 0:
                step = value
            elif field == 5 and wire == 2:
                summary = value
        if not summary:
            continue
        for field, wire, value in _fields(summary):
            if field != 1 or wire != 2:
                continue
            tag, number = "", None
            for vfield, vwire, vvalue in _fields(value):
                if vfield == 1 and vwire == 2:
                    tag = vvalue.decode("utf-8", "replace")
                elif vfield == 2 and vwire == 5:
                    number = vvalue
                elif vfield == 8 and vwire == 2:
                    number = _scalar_from_tensor(vvalue)
            if tag and number is not None:
                yield tag, float(step), wall, float(number)


# ------------------------------------------------------------------- store
async def import_file(conn, project_id: str, run_key: str, path: str) -> dict:
    run_id = await runs_store.upsert(conn, project_id, run_key,
                                     name=run_key.upper())
    counts = {}
    points, skipped = [], 0
    found = await asyncio.to_thread(lambda: list(scalars(path)))
    existing = await metrics.measured_for(
        conn, run_id, [(tag, step) for tag, step, _, _ in found])
    for tag, step, wall, value in found:
        if (tag, step, value) in existing:
            # Re-importing the same event file must not inflate the series.
            skipped += 1
            continue
        key = (tag, step)
        attempt = counts.get(key, 0)
        counts[key] = attempt + 1
        existing.add((tag, step, value))
        points.append((tag, step, attempt, value, wall or time.time()))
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
    """Import one event file, or every event file under a directory."""
    import os

    if os.path.isdir(path):
        files = sorted(
            os.path.join(root, name)
            for root, _, names in os.walk(path)
            for name in names if name.startswith("events.out.tfevents"))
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
        raise FileNotFoundError(f"no event files under {path}")
    return total