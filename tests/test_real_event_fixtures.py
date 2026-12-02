# SPDX-License-Identifier: AGPL-3.0-or-later

"""Read event files written by the frameworks themselves.

`tests/fixtures/tensorboard` holds files produced by PyTorch SummaryWriter,
Lightning TensorBoardLogger and a HuggingFace Trainer run. The synthetic
tests in test_event_dir.py pin the parser against hand-built records; these
pin it against three real producers, including the hparams plugin event
PyTorch writes into a second file in the same run directory.

Regenerate with tools/make_event_fixtures.py when a framework changes its
event format.
"""
import os
import time

from sqlalchemy import select

from spice_monitor.sources.event_dir import EventDirSource
from spice_monitor.store.db import connect, init
from spice_monitor.store.models import Metric, Org, Project, Run

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures", "tensorboard")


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


async def _scan(tmp_path, name):
    conn = await _db(tmp_path)
    source = EventDirSource(os.path.join(FIXTURES, name), "p")
    result = await source.scan(conn)
    return conn, source, result


class _Scanned:
    """An open session plus what the scan produced; closes on exit."""

    def __init__(self, conn, source, result):
        self.conn, self.source, self.result = conn, source, result

    async def __aenter__(self):
        return self.conn, self.source, self.result

    async def __aexit__(self, *_exc):
        await self.conn.close()


async def _run_id(conn, run_key: str) -> str:
    found = (await conn.execute(
        select(Run.id).where(Run.key == run_key))).scalar_one_or_none()
    assert found, f"run {run_key!r} was not created"
    return found


async def _tags(conn, run_key):
    run_id = await _run_id(conn, run_key)
    return set((await conn.execute(
        select(Metric.key).where(Metric.run_id == run_id)
        .distinct())).scalars().all())


async def _series(conn, run_key, tag):
    run_id = await _run_id(conn, run_key)
    found = (await conn.execute(
        select(Metric.step, Metric.value)
        .where(Metric.run_id == run_id, Metric.key == tag)
        .order_by(Metric.step))).all()
    return [(item.step, item.value) for item in found]


async def test_pytorch_summary_writer_scalars_and_hparams(tmp_path):
    async with _Scanned(*await _scan(tmp_path, "torch")) as (conn, _source, result):
        assert result["runs"] == 1
        assert await _tags(conn, "run-a") >= {"loss", "accuracy"}
        assert [round(value, 3) for _, value
                in await _series(conn, "run-a", "loss")] == [
            1.0, 0.5, 0.333, 0.25, 0.2]
        # add_hparams writes a second event file in the same directory; both
        # belong to one run, and the session hparams survive the merge.
        config = (await conn.execute(
            select(Run.config).where(Run.key == "run-a"))).scalar_one()
        config = config or ""
        assert "0.001" in config and "32" in config


async def test_lightning_logger_nested_version_dir(tmp_path):
    async with _Scanned(*await _scan(tmp_path, "lightning")) as (conn, _source, result):
        assert result["runs"] == 1
        key = "run-lt/version_0"
        assert await _tags(conn, key) >= {"train/loss", "val/loss"}
        assert [round(value, 2) for _, value
                in await _series(conn, key, "train/loss")] == [0.9, 0.6, 0.4]


async def test_huggingface_trainer_writes_readable_scalars(tmp_path):
    async with _Scanned(*await _scan(tmp_path, "huggingface")) as (conn, _source, result):
        assert result["runs"] == 1
        tags = await _tags(conn, "run-hf")
        assert {"train/loss", "train/learning_rate", "train/epoch"} <= tags
        points = await _series(conn, "run-hf", "train/loss")
        assert points and all(value > 0 for _, value in points)


async def test_a_second_scan_of_a_real_fixture_adds_nothing(tmp_path):
    async with _Scanned(*await _scan(tmp_path, "torch")) as (conn, source, _result):
        again = await source.scan(conn)
        assert again["points"] == 0