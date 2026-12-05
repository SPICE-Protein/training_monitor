# SPDX-License-Identifier: AGPL-3.0-or-later

"""Watch a VisualDL logdir without installing VisualDL.

VisualDL, PaddlePaddle's own logger, writes one directory per run and a file
named `vdlrecords.<timestamp>.log` inside it. The framing is simpler than
TensorBoard's: an 8 byte little-endian length followed by a serialized
`Record` protobuf, with no CRC. A short tail is therefore a record still
being appended, and it is retried on the next scan.

The fields this monitor needs from `record.proto`:

    Record       values = 1 (repeated message)
    Value        id = 1 (varint, the step), tag = 2, timestamp = 3
                 (milliseconds), value = 4 (float), meta_data = 10,
                 hparam = 13, tag_value = 14
    Value.TagValue  tag = 1, value = 2 (float)
    Value.MetaData  display_name = 1
    Value.HParam    hparamInfos = 1 (repeated HparamInfo)
    HparamInfo      int_value = 1, float_value = 2 (double),
                    string_value = 3, name = 4

`LogWriter.add_scalars` writes a `tag_value` instead of `value`; VisualDL
itself displays those as `<main_tag>_<sub_tag>`, so the same key is used
here. Images, audio, histograms and curves are skipped.
"""
from __future__ import annotations

import os
import struct

from .record_dir import RecordDirSource
from .tensorboard_import import _fields

MAX_RECORD = 64 << 20


def _text(buf: bytes) -> str:
    return buf.decode("utf-8", "replace")


def _hparam(buf: bytes) -> dict:
    out = {}
    for field, wire, value in _fields(buf):
        if field != 1 or wire != 2:      # HParam.hparamInfos
            continue
        name, number = "", None
        for ifield, iwire, ivalue in _fields(value):
            if ifield == 1 and iwire == 0:
                number = int(ivalue)     # int_value
            elif ifield == 2 and iwire == 1:
                number = float(ivalue)   # float_value
            elif ifield == 3 and iwire == 2:
                number = _text(ivalue)   # string_value
            elif ifield == 4 and iwire == 2:
                name = _text(ivalue)
        if name and number is not None:
            out[name] = number
    return out


def parse_record(payload: bytes) -> dict:
    """The parts of one VisualDL `Record` this monitor stores."""
    scalars: list[tuple[str, float, float, float]] = []
    display_name, hparams = "", {}
    for field, wire, value in _fields(payload):
        if field != 1 or wire != 2:      # Record.values
            continue
        step, tag, wall, number, sub_tag = 0, "", 0.0, None, ""
        for vfield, vwire, vvalue in _fields(value):
            if vfield == 1 and vwire == 0:
                step = int(vvalue)
            elif vfield == 2 and vwire == 2:
                tag = _text(vvalue)
            elif vfield == 3 and vwire == 0:
                wall = float(vvalue) / 1000.0   # VisualDL writes milliseconds
            elif vfield == 4 and vwire == 5:
                number = float(vvalue)
            elif vfield == 10 and vwire == 2:
                for mfield, mwire, mvalue in _fields(vvalue):
                    if mfield == 1 and mwire == 2:
                        display_name = _text(mvalue)
            elif vfield == 13 and vwire == 2:
                hparams.update(_hparam(vvalue))
            elif vfield == 14 and vwire == 2:
                for sfield, swire, svalue in _fields(vvalue):
                    if sfield == 1 and swire == 2:
                        sub_tag = _text(svalue)
                    elif sfield == 2 and swire == 5:
                        number = float(svalue)
        if tag and number is not None:
            # `add_sub_tag` in VisualDL's data manager: the main tag and the
            # sub tag join with an underscore, the same label the UI shows.
            scalars.append((f"{tag}_{sub_tag}" if sub_tag else tag,
                            float(step), number, wall))
    return {"scalars": scalars, "hparams": hparams, "name": display_name}


def iter_records(path: str, offset: int = 0, state: dict | None = None):
    """Yield complete `Record` payloads, updating `state["offset"]` as it goes.

    A length over `MAX_RECORD` is a sign that the file is not a VisualDL log
    or that its framing broke; `state["error"]` reports it and reading stops
    at the last good record.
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
                data = f.read(length)
                if len(data) < length:
                    return              # partial record, retry next scan
                pos = start + 8 + length
                state["offset"] = pos
                yield data
    except OSError as exc:
        state["error"] = str(exc)


def vdl_files(root: str) -> list[str]:
    found = []
    for directory, _, names in os.walk(root):
        for name in names:
            if "vdlrecords" in name and name.endswith(".log"):
                found.append(os.path.join(directory, name))
    return sorted(found)


class VisualDLDirSource(RecordDirSource):
    """One project's view of a VisualDL logdir."""

    adapter = "visualdl-dir"

    def files(self, root: str) -> list[str]:
        return vdl_files(root)

    def records(self, path: str, start: int, state: dict):
        return iter_records(path, start, state)

    def parse(self, payload: bytes) -> dict:
        return parse_record(payload)
