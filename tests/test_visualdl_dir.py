# SPDX-License-Identifier: AGPL-3.0-or-later

import os
import struct
import time

import pytest

from sqlalchemy import select

from spice_monitor.sources import visualdl_dir, visualdl_import
from spice_monitor.sources.visualdl_dir import VisualDLDirSource
from spice_monitor.store.db import connect, init
from spice_monitor.store.models import Metric, Org, Project, Run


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


def _value(step: int, tag: str, value: float | None = None, *,
           wall_ms: int = 0, sub_tag: str = "", sub_value: float | None = None,
           display_name: str = "", hparams: dict | None = None) -> bytes:
    out = _vi(1, step) + _ld(2, tag.encode())
    if wall_ms:
        out += _vi(3, wall_ms)
    if value is not None:
        out += _f32(4, value)
    if display_name:
        out += _ld(10, _ld(1, display_name.encode()))
    if hparams:
        infos = b""
        for name, number in hparams.items():
            if isinstance(number, int):
                infos += _ld(1, _vi(1, number) + _ld(4, name.encode()))
            elif isinstance(number, str):
                infos += _ld(1, _ld(3, number.encode())
                             + _ld(4, name.encode()))
            else:
                infos += _ld(1, _f64(2, float(number)) + _ld(4, name.encode()))
        out += _ld(13, infos)
    if sub_tag:
        out += _ld(14, _ld(1, sub_tag.encode()) + _f32(2, sub_value))
    return out


def _proto(*values: bytes) -> bytes:
    return b"".join(_ld(1, value) for value in values)


def _record(*values: bytes) -> bytes:
    payload = _proto(*values)
    return struct.pack("<Q", len(payload)) + payload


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


def test_parse_record_reads_scalars_sub_tags_hparams_and_name():
    parsed = visualdl_dir.parse_record(_proto(
        _value(0, "meta_data_tag", display_name="Paddle run"),
        _value(7, "train/loss", 0.25, wall_ms=1_700_000_000_000),
        _value(8, "sin_and_cos", sub_tag="sin", sub_value=0.5),
        _value(0, "hparam", hparams={"lr": 0.001, "batch": 32,
                                     "opt": "sgd"})))
    assert parsed["name"] == "Paddle run"
    assert parsed["hparams"] == {"lr": 0.001, "batch": 32, "opt": "sgd"}
    assert parsed["scalars"][0][0] == "train/loss"
    assert parsed["scalars"][0][1:] == pytest.approx(
        (7.0, 0.25, 1_700_000_000.0))
    assert parsed["scalars"][1][0] == "sin_and_cos_sin"
    assert parsed["scalars"][1][1:] == pytest.approx((8.0, 0.5, 0.0))


async def test_scan_reads_only_new_records(tmp_path):
    async with await _db(tmp_path) as conn:
        root = str(tmp_path / "runs")
        path = os.path.join(root, "run-a", "vdlrecords.1700000000.log")
        _write(path, [_record(_value(1, "train/loss", 0.9))])

        source = VisualDLDirSource(root, "p")
        first = await source.scan(conn)
        assert first["runs"] == 1 and first["points"] == 1

        _write(path, [_record(_value(2, "train/loss", 0.4))], append=True)
        second = await source.scan(conn)
        assert second["points"] == 1
        assert (await source.scan(conn))["points"] == 0

        rows = (await conn.execute(
            select(Metric.step, Metric.value).order_by(Metric.step))).all()
        assert [r.step for r in rows] == [1, 2]
        run = await _run(conn, "run-a")
        assert run["adapter"] == "visualdl-dir" and run["summary"]


async def test_a_partial_record_is_retried_not_lost(tmp_path):
    async with await _db(tmp_path) as conn:
        root = str(tmp_path / "runs")
        path = os.path.join(root, "run-a", "vdlrecords.1.log")
        second = _record(_value(2, "train/loss", 0.4))
        _write(path, [_record(_value(1, "train/loss", 0.9))])
        with open(path, "ab") as f:
            f.write(second[:8 + 3])         # header and part of the payload

        source = VisualDLDirSource(root, "p")
        assert (await source.scan(conn))["points"] == 1
        with open(path, "ab") as f:
            f.write(second[11:])
        assert (await source.scan(conn))["points"] == 1

        rows = (await conn.execute(
            select(Metric.step).order_by(Metric.step))).scalars().all()
        assert list(rows) == [1, 2]


async def test_an_implausible_length_stops_at_the_last_good_record(tmp_path):
    async with await _db(tmp_path) as conn:
        root = str(tmp_path / "runs")
        path = os.path.join(root, "run-a", "vdlrecords.1.log")
        good = _record(_value(1, "train/loss", 0.9))
        _write(path, [good])
        with open(path, "ab") as f:
            f.write(struct.pack("<Q", 1 << 40))

        out = await VisualDLDirSource(root, "p").scan(conn)
        assert out["points"] == 1
        assert out["errors"] and "implausible" in out["errors"][0]["error"]


async def test_several_files_merge_into_one_run_with_attempts(tmp_path):
    async with await _db(tmp_path) as conn:
        root = str(tmp_path / "runs")
        _write(os.path.join(root, "run-a", "rank0", "vdlrecords.1.log"),
               [_record(_value(1, "train/loss", 0.9))])
        _write(os.path.join(root, "run-a", "rank1", "vdlrecords.2.log"),
               [_record(_value(1, "train/loss", 0.8))])

        out = await VisualDLDirSource(root, "p").scan(conn)
        assert out["runs"] == 1 and out["files"] == 2 and out["points"] == 2
        rows = (await conn.execute(
            select(Metric.attempt, Metric.value).where(
                Metric.key == "train/loss").order_by(Metric.attempt))).all()
        assert [r.attempt for r in rows] == [0, 1]
        assert rows[0].value == pytest.approx(0.9)
        assert rows[1].value == pytest.approx(0.8)


async def test_display_name_names_the_run(tmp_path):
    async with await _db(tmp_path) as conn:
        root = str(tmp_path / "runs")
        path = os.path.join(root, "run-a", "vdlrecords.1.log")
        _write(path, [_record(
            _value(0, "meta_data_tag", display_name="Paddle run"),
            _value(1, "train/loss", 0.9))])

        await VisualDLDirSource(root, "p").scan(conn)
        assert (await _run(conn, "run-a"))["name"] == "Paddle run"


async def test_run_json_wins_over_the_writer_display_name(tmp_path):
    async with await _db(tmp_path) as conn:
        root = str(tmp_path / "runs")
        run_dir = os.path.join(root, "run-a")
        _write(os.path.join(run_dir, "vdlrecords.1.log"), [_record(
            _value(0, "meta_data_tag", display_name="Paddle run"),
            _value(1, "train/loss", 0.9),
            _value(0, "hparam", hparams={"lr": 0.01}))])
        with open(os.path.join(run_dir, "run.json"), "w",
                  encoding="utf-8") as f:
            f.write('{"name": "Experiment A", "state": "done", '
                    '"config": {"model": "x"}, "summary": {"note": "ok"}}')

        await VisualDLDirSource(root, "p").scan(conn)
        run = await _run(conn, "run-a")
        assert run["name"] == "Experiment A"
        assert run["state"] == "done"
        assert '"model": "x"' in run["config"]
        assert '"lr": 0.01' in run["config"]
        assert '"note": "ok"' in run["summary"]


def test_the_project_config_selects_the_visualdl_watcher():
    from spice_monitor.sources.manager import source_for

    source = source_for("p", {"source": {"type": "visualdl-dir",
                                         "dir": "/data/vdl"}})
    assert isinstance(source, VisualDLDirSource)
    assert source.root == "/data/vdl" and source.merge_ranks is True

    flat = source_for("p", {"source": {"type": "visualdl-dir",
                                       "dir": "/data/vdl",
                                       "merge_ranks": False}})
    assert flat.merge_ranks is False


def test_vdl_file_name_detection_ignores_graphs_and_other_files(tmp_path):
    os.makedirs(tmp_path / "run-a")
    open(tmp_path / "run-a" / "vdlrecords.1700000000.log", "wb").close()
    open(tmp_path / "run-a" / "vdlgraph.1700000000.log", "wb").close()
    open(tmp_path / "run-a" / "vdlrecords.1700000000.log.index", "wb").close()
    assert visualdl_dir.vdl_files(str(tmp_path)) == [
        str(tmp_path / "run-a" / "vdlrecords.1700000000.log")]


async def test_import_path_stores_a_file_once_and_merges_hparams(tmp_path):
    async with await _db(tmp_path) as conn:
        root = str(tmp_path / "runs")
        _write(os.path.join(root, "run-a", "vdlrecords.1.log"), [_record(
            _value(0, "meta_data_tag", display_name="Paddle run"),
            _value(1, "train/loss", 0.9),
            _value(0, "hparam", hparams={"lr": 0.01}))])

        first = await visualdl_import.import_path(conn, "p", "run-a", root)
        assert first["files"] == 1 and first["points"] == 1
        again = await visualdl_import.import_path(conn, "p", "run-a", root)
        assert again["points"] == 0 and again["skipped"] == 1

        run = await _run(conn, "run-a")
        assert run["name"] == "Paddle run"
        assert '"lr": 0.01' in run["config"]
        values = (await conn.execute(
            select(Metric.value))).scalars().all()
        assert values == pytest.approx([0.9])


async def test_import_path_refuses_a_directory_without_logs(tmp_path):
    async with await _db(tmp_path) as conn:
        empty = tmp_path / "empty"
        empty.mkdir()
        with pytest.raises(FileNotFoundError):
            await visualdl_import.import_path(conn, "p", "run-a", str(empty))
