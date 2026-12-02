# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import os
import time

from sqlalchemy import select

from spice_monitor.sources import swanlab_import, wandb_import
from spice_monitor.store import runs as runs_store
from spice_monitor.store.db import connect, init
from spice_monitor.store.models import Metric, Org, Project

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


async def _db(tmp_path):
    path = str(tmp_path / "m.db")
    await init(path)
    conn = connect(path)
    await conn.execute(Org.__table__.insert().values(
        id="o", slug="lab", name="Lab", created_at=0))
    await conn.execute(Project.__table__.insert().values(
        id="p", org_id="o", slug="exp", name="Exp", created_at=0))
    await conn.commit()
    return conn


async def test_a_wandb_run_directory_becomes_a_run(tmp_path):
    files = tmp_path / "wandb" / "run-1" / "files"
    files.mkdir(parents=True)
    (files / "config.json").write_text(json.dumps({"lr": 0.01, "batch": 8}))
    (files / "wandb-summary.json").write_text(
        json.dumps({"_step": 2, "loss": 0.25, "_runtime": 30}))
    (files / "wandb-history.jsonl").write_text("\n".join([
        json.dumps({"_step": 1, "_timestamp": 1700000000, "loss": 0.8,
                    "acc": 0.4, "_runtime": 10}),
        json.dumps({"_step": 2, "_timestamp": 1700000001, "loss": 0.5,
                    "acc": 0.6, "_runtime": 20}),
    ]))
    async with await _db(tmp_path) as conn:
        out = await wandb_import.import_path(conn, "p",
                                             str(tmp_path / "wandb"))
        assert out["runs"] == 1 and out["points"] == 5
        run = await runs_store.by_key(conn, "p", "run-1")
        assert run["config"]["lr"] == 0.01
        loss = (await conn.execute(
            select(Metric.step, Metric.value)
            .where(Metric.run_id == run["id"], Metric.key == "loss")
            .order_by(Metric.step))).all()
        assert [(row.step, row.value) for row in loss] == \
            [(1.0, 0.8), (2.0, 0.5), (2.0, 0.25)]
        again = await wandb_import.import_path(conn, "p",
                                               str(tmp_path / "wandb"))
        assert again["points"] == 0 and again["skipped"] == 5


async def test_a_swanlab_csv_directory_becomes_a_run(tmp_path):
    root = tmp_path / "swan"
    root.mkdir()
    (root / "config.json").write_text(json.dumps({"model": "tiny"}))
    (root / "run-a.csv").write_text(
        "step,loss,acc\n0,1.0,0.1\n1,0.5,0.4\n2,0.2,0.7\n")
    async with await _db(tmp_path) as conn:
        out = await swanlab_import.import_path(conn, "p", str(root))
        assert out["runs"] == 1 and out["points"] == 6
        run = await runs_store.by_key(conn, "p", "run-a")
        assert run["config"]["model"] == "tiny"
        keys = set((await conn.execute(
            select(Metric.key).where(Metric.run_id == run["id"])
            .distinct())).scalars().all())
        assert keys == {"loss", "acc"}


async def test_a_wandb_json_export_reads_history_lists(tmp_path):
    path = tmp_path / "runs.json"
    path.write_text(json.dumps({"runs": [{
        "name": "json-run", "config": {"lr": 0.2}, "state": "finished",
        "history": [{"_step": 0, "loss": 2.0}, {"_step": 1, "loss": 1.0}],
        "summary": {"loss": 1.0}}]}))
    async with await _db(tmp_path) as conn:
        out = await wandb_import.import_path(conn, "p", str(path), prefix="w-")
        assert out["runs"] == 1
        run = await runs_store.by_key(conn, "p", "w-json-run")
        assert run["state"] == "finished"
        assert run["config"]["lr"] == 0.2


