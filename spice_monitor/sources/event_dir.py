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

import os
import struct

from .record_dir import RecordDirSource
from .tensorboard_import import _fields, _scalar_from_tensor

CRC32C_POLY = 0x82F63B78
MAX_RECORD = 64 << 20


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


class EventDirSource(RecordDirSource):
    """One project's view of a TensorBoard logdir."""

    adapter = "event-dir"

    def files(self, root: str) -> list[str]:
        return event_files(root)

    def records(self, path: str, start: int, state: dict):
        return iter_records(path, start, state)

    def parse(self, payload: bytes) -> dict:
        event = parse_event(payload)
        return {"scalars": [(tag, event["step"], value, event["wall"])
                            for tag, value in event["scalars"]],
                "hparams": event["hparams"]}
