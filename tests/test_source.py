# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import os

from sqlalchemy import select

from spice_monitor.profiles.spice.source import SpiceSource, launched_proteins
from spice_monitor.store import db, metrics, runs
from spice_monitor.store.models import Metric, Run

from sync_store import first


def _build(tmp_path):
    build = tmp_path / "build"
    state = build / "state"
    run_dir = state / "runs" / "posttrain" / "1hyq"
    run_dir.mkdir(parents=True)
    (state / "checkpoints" / "posttrain").mkdir(parents=True)
    (run_dir / "metrics.csv").write_text(
        "ep,b_q_mean,n_survivors,env_ph\n"
        "11,0.85,3,6.4\n"
        "12,0.864,2,6.5\n"
        "12,nan,0,6.5\n")
    (run_dir / "pathb_candidates.csv").write_text(
        "ep,mutations,fitness\n0,A5V,2200\n0,A5V,2280\n0,L9F,2100\n")
    (run_dir / "coverage.csv").write_text(
        "ep,ph,temp,ionic,kind\n-1,7.0,298.0,0.15,anchor\n")
    (build / "supervisor.log").write_text(
        "supervisor start: proteins=['1hyq', '1nar'] max_ep=20\n")
    return str(build)


async def _scan(tmp_path):
    path = str(tmp_path / "m.db")
    await db.init(path)
    async with db.connect(path) as conn:
        src = SpiceSource(_build(tmp_path), "pid")
        first = await src.scan(conn)
        second = await src.scan(conn)
        run = (await conn.execute(
            select(*Run.__table__.c).where(Run.key == "1hyq"))).first()
        series = await metrics.series(conn, run.id, "b_q_mean", 100)
        summary = (await conn.execute(
            select(Run.summary, Run.state).where(Run.key == "1hyq"))).first()
        return first, second, series, summary


async def test_scan_is_idempotent_and_keeps_the_rerun(tmp_path):
    first, second, series, summary = await _scan(tmp_path)
    assert first["points"] > 0
    assert second["points"] == 0          # nothing new on disk
    assert series == [[11, 0.85], [12, 0.864], [12, None]]
    assert '"pathb_n": 2' in summary.summary  # deduped on (ep, mutations)
    assert summary.state == "partial"


def test_banner_above_a_long_poll_tail(tmp_path):
    log = tmp_path / "sup.log"
    with open(log, "w") as f:
        f.write("supervisor start: proteins=['1hyq', '1nar'] max_ep=20\n")
        for _ in range(6000):
            f.write("[2026-12-01 00:00:00] kernel status: running\n")
    assert launched_proteins(str(log)) == ["1hyq", "1nar"]


async def test_nan_survivors_do_not_break_the_summary(tmp_path):
    """A crash row logs NaN, which the metric store keeps as NULL; the
    summary must report that as "unknown" instead of failing the scan."""
    build = _build(tmp_path)
    path = os.path.join(build, "state", "runs", "posttrain", "1hyq",
                        "metrics.csv")
    with open(path, "w") as f:
        f.write("ep,b_q_mean,n_survivors,env_ph\n"
                "1,0.80,2,6.4\n"
                "2,0.82,nan,6.4\n")
    db_path = str(tmp_path / "m.db")
    await db.init(db_path)
    async with db.connect(db_path) as conn:
        await SpiceSource(build, "pid").scan(conn)
        row = (await conn.execute(
            select(Run.summary).where(Run.key == "1hyq"))).first()
    summary = json.loads(row.summary)
    assert summary["last_survivors"] is None
    assert summary["last_q"] == 0.82


async def test_rescan_keeps_fields_another_writer_published(tmp_path):
    """The training loop's heartbeat stamps `code`; a rescan cannot see it in
    the files, but it must not delete it from the run page."""
    build = _build(tmp_path)
    db_path = str(tmp_path / "m.db")
    await db.init(db_path)
    async with db.connect(db_path) as conn:
        src = SpiceSource(build, "pid")
        await src.scan(conn)
        row = (await conn.execute(
            select(Run.id).where(Run.key == "1hyq"))).first()
        await runs.update_summary(conn, row.id, {"code": "model abc main clean"})
        await src.scan(conn)
        summary = json.loads((await conn.execute(
            select(Run.summary).where(Run.key == "1hyq"))).first().summary)
    assert summary["code"] == "model abc main clean"
    assert summary["episodes"] == 13       # 11, 12 and the rerun row


async def test_partial_line_is_not_consumed(tmp_path):
    build = _build(tmp_path)
    path = os.path.join(build, "state", "runs", "posttrain", "1hyq", "metrics.csv")
    with open(path, "a") as f:
        f.write("13,0.9,3,6.5\n14,0.9")      # second line is still being written
    db_path = str(tmp_path / "m.db")
    await db.init(db_path)
    async with db.connect(db_path) as conn:
        src = SpiceSource(build, "pid")
        await src.scan(conn)
        run = (await conn.execute(
            select(Run.__table__.c.id).where(Run.key == "1hyq"))).first()
        steps = (await conn.execute(
            select(Metric.step).where(Metric.run_id == run.id)
            .distinct().order_by(Metric.step))).scalars().all()
        assert 13.0 in steps and 14.0 not in steps
        with open(path, "a") as f:
            f.write(",3,6.5\n")
        await src.scan(conn)
        steps = (await conn.execute(
            select(Metric.step).where(Metric.run_id == run.id)
            .distinct().order_by(Metric.step))).scalars().all()
        assert 14.0 in steps