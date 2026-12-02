# SPDX-License-Identifier: AGPL-3.0-or-later

import os
import struct
import time

import pytest

from sqlalchemy import select

from spice_monitor.sources import event_dir
from spice_monitor.sources.event_dir import EventDirSource
from spice_monitor.store.db import connect, init
from spice_monitor.store.models import EventFile, Metric, Org, Project, Run


def _varint(n: int) -> bytes:
    out = b""
    while True:
        byte = n & 0x7F
        n >>= 7
        out += bytes([byte | (0x80 if n else 0)])
        if not n:
            return out


def _key(field: int, wire: int) -> bytes:
    return _varint(field << 3 | wire)


def _ld(field: int, data: bytes) -> bytes:
    return _key(field, 2) + _varint(len(data)) + data


def _f32(field: int, value: float) -> bytes:
    return _key(field, 5) + struct.pack("<f", value)


def _f64(field: int, value: float) -> bytes:
    return _key(field, 1) + struct.pack("<d", value)


def _vi(field: int, value: int) -> bytes:
    return _key(field, 0) + _varint(value)


def _event(step: int, tag: str, value: float, tensor: bool = False,
           metadata: bytes = b"") -> bytes:
    if tensor:
        payload = _vi(1, 1) + _ld(4, struct.pack("<f", value))
        val = _ld(1, tag.encode()) + _ld(8, payload)
    else:
        val = _ld(1, tag.encode()) + _f32(2, value)
    if metadata:
        val += _ld(9, metadata)
    return _f64(1, 100.0 + step) + _vi(2, step) + _ld(5, _ld(1, val))


def _record(payload: bytes) -> bytes:
    head = struct.pack("<Q", len(payload))
    return (head + struct.pack("<I", event_dir.masked_crc(head)) + payload
            + struct.pack("<I", event_dir.masked_crc(payload)))


def _hparams_metadata(hparams: dict) -> bytes:
    session = b"".join(
        _ld(1, _ld(1, key.encode()) + _ld(2, _f64(2, float(value))))
        for key, value in hparams.items())
    content = _ld(3, session)               # HParamsPluginData.session_start_info
    plugin = _ld(1, b"hparams") + _ld(2, content)
    return _ld(1, plugin)                   # SummaryMetadata.plugin_data


def _write(path: str, records: list[bytes], append: bool = False) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "ab" if append else "wb") as f:
        for record in records:
            f.write(record)


async def _db(tmp_path):
    path = str(tmp_path / "m.db")
    await init(path)
    conn = connect(path)
    now = time.time()
    await conn.execute(Org.__table__.insert().values(
        id="o", slug="lab", name="Lab", created_at=now))
    await conn.execute(Project.__table__.insert().values(
        id="p", org_id="o", slug="exp", name="Exp", created_at=now))
    await conn.commit()
    return conn


async def _run(conn, key: str):
    return dict((await conn.execute(
        select(*Run.__table__.c).where(Run.key == key))).one()._mapping)


def test_crc32c_matches_the_standard_vector():
    assert event_dir.crc32c(b"123456789") == 0xE3069283


def test_parse_event_reads_scalars_and_hparams():
    first = event_dir.parse_event(_event(7, "loss", 0.25))
    assert len(first["scalars"]) == 1
    tag, value = first["scalars"][0]
    assert tag == "loss" and value == pytest.approx(0.25)

    second = event_dir.parse_event(_event(
        8, "lr", 0.001, metadata=_hparams_metadata({"lr": 0.001, "batch": 32})))
    assert len(second["scalars"]) == 1
    tag, value = second["scalars"][0]
    assert tag == "lr" and value == pytest.approx(0.001)
    assert second["hparams"] == {"lr": 0.001, "batch": 32.0}


async def test_scan_reads_only_new_records(tmp_path):
    async with await _db(tmp_path) as conn:
        root = str(tmp_path / "runs")
        path = os.path.join(root, "run-a", "events.out.tfevents.1")
        _write(path, [_record(_event(1, "loss", 0.9))])

        source = EventDirSource(root, "p")
        first = await source.scan(conn)
        assert first["runs"] == 1 and first["points"] == 1

        _write(path, [_record(_event(2, "loss", 0.4))], append=True)
        second = await source.scan(conn)
        assert second["points"] == 1
        assert (await source.scan(conn))["points"] == 0

        rows = (await conn.execute(
            select(Metric.step, Metric.value).order_by(Metric.step))).all()
        assert [r.step for r in rows] == [1, 2]
        run = await _run(conn, "run-a")
        assert run["summary"]


async def test_a_partial_record_is_retried_not_lost(tmp_path):
    async with await _db(tmp_path) as conn:
        root = str(tmp_path / "runs")
        path = os.path.join(root, "run-a", "events.out.tfevents.1")
        second = _record(_event(2, "loss", 0.4))
        _write(path, [_record(_event(1, "loss", 0.9))])
        with open(path, "ab") as f:
            f.write(second[:9])             # header and part of the CRC

        source = EventDirSource(root, "p")
        assert (await source.scan(conn))["points"] == 1
        with open(path, "ab") as f:
            f.write(second[9:])
        assert (await source.scan(conn))["points"] == 1

        rows = (await conn.execute(
            select(Metric.step).order_by(Metric.step))).scalars().all()
        assert list(rows) == [1, 2]


async def test_a_bad_crc_stops_at_the_last_good_record(tmp_path):
    async with await _db(tmp_path) as conn:
        root = str(tmp_path / "runs")
        path = os.path.join(root, "run-a", "events.out.tfevents.1")
        good = _record(_event(1, "loss", 0.9))
        bad = bytearray(_record(_event(2, "loss", 0.4)))
        bad[-1] ^= 0xFF
        _write(path, [good, bytes(bad)])

        out = await EventDirSource(root, "p").scan(conn)
        assert out["points"] == 1
        assert out["errors"] and "crc" in out["errors"][0]["error"]
        offset = (await conn.execute(
            select(EventFile.offset)
            .where(EventFile.path == path))).scalar_one()
        assert offset == len(good)


async def test_several_event_files_merge_into_one_run_with_attempts(tmp_path):
    async with await _db(tmp_path) as conn:
        root = str(tmp_path / "runs")
        _write(os.path.join(root, "run-a", "rank0", "events.out.tfevents.1"),
               [_record(_event(1, "loss", 0.9))])
        _write(os.path.join(root, "run-a", "rank1", "events.out.tfevents.2"),
               [_record(_event(1, "loss", 0.8))])

        out = await EventDirSource(root, "p").scan(conn)
        assert out["runs"] == 1 and out["files"] == 2 and out["points"] == 2
        rows = (await conn.execute(
            select(Metric.attempt, Metric.value).where(Metric.key == "loss")
            .order_by(Metric.attempt))).all()
        assert [r.attempt for r in rows] == [0, 1]
        assert rows[0].value == pytest.approx(0.9)
        assert rows[1].value == pytest.approx(0.8)


async def test_merge_ranks_can_be_turned_off(tmp_path):
    async with await _db(tmp_path) as conn:
        root = str(tmp_path / "runs")
        _write(os.path.join(root, "run-a", "rank0", "events.out.tfevents.1"),
               [_record(_event(1, "loss", 0.9))])
        _write(os.path.join(root, "run-a", "rank1", "events.out.tfevents.2"),
               [_record(_event(1, "loss", 0.8))])

        out = await EventDirSource(root, "p", merge_ranks=False).scan(conn)
        assert out["runs"] == 2
        keys = (await conn.execute(
            select(Run.key).order_by(Run.key))).scalars().all()
        assert list(keys) == ["run-a/rank0", "run-a/rank1"]


async def test_run_json_supplies_state_config_and_name(tmp_path):
    async with await _db(tmp_path) as conn:
        root = str(tmp_path / "runs")
        run_dir = os.path.join(root, "run-a")
        _write(os.path.join(run_dir, "events.out.tfevents.1"),
               [_record(_event(1, "loss", 0.9))])
        with open(os.path.join(run_dir, "run.json"), "w",
                  encoding="utf-8") as f:
            f.write('{"name": "Experiment A", "state": "done", '
                    '"config": {"model": "x"}, "summary": {"note": "ok"}}')

        await EventDirSource(root, "p").scan(conn)
        run = await _run(conn, "run-a")
        assert run["name"] == "Experiment A"
        assert run["state"] == "done"
        assert '"model": "x"' in run["config"]
        assert '"note": "ok"' in run["summary"]


def test_the_project_config_selects_the_event_watcher():
    from spice_monitor.sources.manager import source_for

    source = source_for("p", {"source": {"type": "event-dir", "dir": "/data/tb"}})
    assert isinstance(source, EventDirSource)
    assert source.root == "/data/tb" and source.merge_ranks is True

    flat = source_for("p", {"source": {"type": "event-dir", "dir": "/data/tb",
                                       "merge_ranks": False}})
    assert flat.merge_ranks is False


@pytest.mark.parametrize("name", ["events.out.tfevents.123", "events.out.tfevents.123.host"])
def test_event_file_name_detection(tmp_path, name):
    os.makedirs(tmp_path / "run-a")
    open(tmp_path / "run-a" / name, "wb").close()
    assert event_dir.event_files(str(tmp_path)) == [str(tmp_path / "run-a" / name)]