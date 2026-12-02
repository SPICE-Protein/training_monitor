# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import os

from sqlalchemy import select

from spice_monitor.sources.csv_dir import CsvDirSource
from spice_monitor.sources.manager import SourceManager, source_for
from spice_monitor.store import db, metrics
from spice_monitor.store.models import Metric, Project, Run, RunTable

from sync_store import count


def _tree(tmp_path):
    root = tmp_path / "experiments"
    a = root / "run-a"
    a.mkdir(parents=True)
    (a / "metrics.csv").write_text(
        "step,loss,accuracy,lr\n"
        "1,0.9,0.10,0.001\n"
        "2,0.6,0.42,0.001\n"
        "3,0.4,0.61,0.0005\n")
    (a / "samples.csv").write_text("step,label\n1,cat\n2,dog\n")
    (a / "run.json").write_text(json.dumps({"name": "Run A", "state": "running"}))
    b = root / "run-b"
    b.mkdir()
    (b / "metrics.csv").write_text(
        "epoch,metric,value\n0,loss,2.5\n0,acc,0.2\n1,loss,1.2\n")
    (b / "train.log").write_text("epoch 0\nepoch 1 done\n")
    return str(root)


async def _conn(tmp_path):
    path = str(tmp_path / "m.db")
    await db.init(path)
    return db.connect(path)


async def _run_id(conn, key: str) -> str:
    return (await conn.execute(
        select(Run.id).where(Run.key == key))).scalar_one()


async def test_wide_and_long_csv_both_land(tmp_path):
    async with await _conn(tmp_path) as conn:
        out = await CsvDirSource(_tree(tmp_path), "pid").scan(conn)
        assert out["runs"] == 2
        a = await _run_id(conn, "run-a")
        b = await _run_id(conn, "run-b")
        assert await metrics.series(conn, a, "loss", 100) == \
            [[1, 0.9], [2, 0.6], [3, 0.4]]
        assert await metrics.series(conn, b, "loss", 100) == [[0, 2.5], [1, 1.2]]
        assert await metrics.series(conn, b, "acc", 100) == [[0, 0.2]]
        assert await metrics.keys(conn, a) == ["accuracy", "loss", "lr"]


async def test_scan_is_incremental_and_keeps_the_rerun(tmp_path):
    root = _tree(tmp_path)
    async with await _conn(tmp_path) as conn:
        src = CsvDirSource(root, "pid")
        assert (await src.scan(conn))["points"] > 0
        assert (await src.scan(conn))["points"] == 0
        # Two rows for the same step: an episode re-run, kept as two attempts.
        with open(os.path.join(root, "run-a", "metrics.csv"), "a") as f:
            f.write("4,0.3,0.70,0.0005\n")
            f.write("4,0.35,0.71,0.0005\n")
        assert (await src.scan(conn))["points"] == 6
        run = await _run_id(conn, "run-a")
        rows = [dict(r._mapping) for r in await conn.execute(
            select(Metric.attempt, Metric.value)
            .where(Metric.run_id == run, Metric.key == "loss",
                   Metric.step == 4).order_by(Metric.attempt))]
        assert [(r["attempt"], r["value"]) for r in rows] == [(0, 0.3), (1, 0.35)]


async def test_tables_summary_and_metadata(tmp_path):
    async with await _conn(tmp_path) as conn:
        await CsvDirSource(_tree(tmp_path), "pid").scan(conn)
        run = dict((await conn.execute(
            select(*Run.__table__.c).where(Run.key == "run-a"))).one()._mapping)
        assert run["name"] == "Run A"
        assert run["state"] == "running"
        summary = json.loads(run["summary"])
        assert summary["steps"] == 3
        assert summary["loss"] == 0.4
        table = (await conn.execute(
            select(RunTable.header, RunTable.nrows)
            .where(RunTable.run_id == run["id"],
                   RunTable.kind == "samples"))).one()
        assert json.loads(table.header) == ["step", "label"]
        assert table.nrows == 2


def test_log_tail_reads_the_run_log(tmp_path):
    src = CsvDirSource(_tree(tmp_path), "pid")
    text = src.log_tail("train", "run-b", 1)
    assert text == "epoch 1 done"


async def test_manager_dispatches_on_source_type(tmp_path):
    root = _tree(tmp_path)
    assert isinstance(source_for("pid", {"source": {"type": "csv-dir", "dir": root}}),
                      CsvDirSource)
    assert source_for("pid", {"source": {"type": "ingest"}}) is None
    async with await _conn(tmp_path) as conn:
        await conn.execute(Project.__table__.insert().values(
            id="pid", org_id="", slug="p", name="P", kind="generic",
            config=json.dumps({"source": {"type": "csv-dir", "dir": root}}),
            created_by="", created_at=0, archived=0))
        await conn.commit()
        out = await SourceManager(str(tmp_path / "m.db")).scan_all(conn)
        assert out["pid"]["runs"] == 2
    assert count(str(tmp_path / "m.db"), Run) == 2