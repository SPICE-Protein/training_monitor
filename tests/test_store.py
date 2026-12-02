# SPDX-License-Identifier: AGPL-3.0-or-later

from spice_monitor.store import db, metrics, runs
from spice_monitor.store.downsample import downsample


async def _session(tmp_path):
    path = str(tmp_path / "m.db")
    await db.init(path)
    return db.connect(path)


async def test_runs_are_scoped_by_project(tmp_path):
    async with await _session(tmp_path) as conn:
        a = await runs.upsert(conn, "p1", "1hyq", name="1HYQ")
        b = await runs.upsert(conn, "p2", "1hyq", name="1HYQ other")
        await conn.commit()
        assert a != b
        assert len(await runs.list_runs(conn, "p1")) == 1
        assert (await runs.by_key(conn, "p1", "1hyq"))["id"] == a
        assert (await runs.by_key(conn, "p2", "1hyq"))["id"] == b


async def test_repeat_episode_keeps_both_attempts(tmp_path):
    async with await _session(tmp_path) as conn:
        rid = await runs.upsert(conn, "p", "1hyq")
        await metrics.log_points(conn, rid, [
            ("b_q_mean", 12, 0, 0.864, 1.0),
            ("b_q_mean", 12, 1, None, 2.0),
        ])
        await conn.commit()
        series = await metrics.series(conn, rid, "b_q_mean", 100)
        assert series == [[12, 0.864], [12, None]]
        assert await metrics.last_measured(conn, rid, "b_q_mean") == (12, 0.864)
        assert (await metrics.last_values(conn, rid))["b_q_mean"][1] is None


async def test_long_series_is_bounded_and_keeps_endpoints(tmp_path):
    async with await _session(tmp_path) as conn:
        rid = await runs.upsert(conn, "p", "long")
        await metrics.log_points(conn, rid, [
            ("loss", float(step), 0, 1.0 / (step + 1), 1.0)
            for step in range(10_000)
        ])
        await conn.commit()
        series = await metrics.series(conn, rid, "loss", 100)
        assert len(series) <= 100
        assert series[0][0] == 0
        assert series[-1][0] == 9_999


async def test_import_lookups_only_read_requested_pairs(tmp_path):
    async with await _session(tmp_path) as conn:
        rid = await runs.upsert(conn, "p", "import")
        await metrics.log_points(conn, rid, [
            ("loss", 0, 0, 1.0, 1.0),
            ("loss", 1, 0, 0.5, 2.0),
            ("acc", 1, 0, 0.9, 3.0),
        ])
        await conn.commit()
        counts = await metrics.counts_for(conn, rid, [("loss", 0), ("loss", 0)])
        assert counts == {("loss", 0.0): 1}
        existing = await metrics.measured_for(
            conn, rid, [("loss", 0), ("loss", 1)])
        assert existing == {("loss", 0.0, 1.0), ("loss", 1.0, 0.5)}


def test_downsample_keeps_shape_and_gaps():
    points = [[i, float(i)] for i in range(5000)]
    points[2500] = [2500, None]
    out = downsample(points, 500)
    assert len(out) <= 520
    assert out[0] == [0, 0.0]
    assert out[-1][0] == 4999
    assert [2500, None] in out


def test_downsample_short_series_is_untouched():
    points = [[i, i * 1.0] for i in range(10)]
    assert downsample(points, 100) == points