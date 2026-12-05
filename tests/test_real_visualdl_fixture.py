# SPDX-License-Identifier: AGPL-3.0-or-later

"""Read a log file written by VisualDL itself.

`tests/fixtures/visualdl` holds a file produced by `visualdl.LogWriter` with
scalars, grouped scalars and hparams. The synthetic tests pin the parser
against hand-built records; this pins it against the real writer.

Regenerate with tools/make_visualdl_fixture.py when VisualDL changes its
format.
"""
import os
import time

from sqlalchemy import select

from spice_monitor.sources.visualdl_dir import VisualDLDirSource
from spice_monitor.store.db import connect, init
from spice_monitor.store.models import Metric, Org, Project, Run

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures", "visualdl")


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


async def test_the_real_writer_produces_readable_scalars_and_hparams(tmp_path):
    conn = await _db(tmp_path)
    source = VisualDLDirSource(FIXTURES, "p")
    out = await source.scan(conn)
    assert out["runs"] == 1 and out["files"] == 1 and out["points"] == 8

    run = dict((await conn.execute(
        select(*Run.__table__.c).where(Run.key == "run-a"))).one()._mapping)
    assert run["name"] == "Real VDL"
    assert '"lr": 0.01' in run["config"]
    assert '"opt": "sgd"' in run["config"]

    rows = (await conn.execute(
        select(Metric.key, Metric.step, Metric.value)
        .where(Metric.key == "train/loss").order_by(Metric.step))).all()
    assert [row.step for row in rows] == [1.0, 2.0, 3.0]
    assert [round(row.value, 3) for row in rows] == [1.0, 0.5, 0.333]

    # add_scalars stores the main and sub tag the way VisualDL displays it.
    keys = set((await conn.execute(
        select(Metric.key).distinct())).scalars().all())
    assert {"train/loss", "eval/acc", "sin_and_cos_sin",
            "sin_and_cos_cos"} <= keys

    assert (await source.scan(conn))["points"] == 0
    await conn.close()
