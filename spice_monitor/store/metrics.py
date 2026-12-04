# SPDX-License-Identifier: AGPL-3.0-or-later

"""Metric series: writes, reads and the handful of aggregates a panel needs."""
from __future__ import annotations

import math

from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError

from .downsample import downsample
from .models import Metric

# A dashboard request is capped before the database is asked for rows. The
# browser cannot draw more than a few thousand points per series usefully, and
# a wider response only spends memory on both sides of the socket.
MAX_POINTS = 4000
MAX_KEYS = 16

# SQLite has a limit on bound parameters; 400 (key, step) pairs stay well
# below it even on builds with the older 999-variable limit.
PAIR_CHUNK = 400

# Six bound values per point. 500 rows stay under SQLite's older 999-variable
# limit and keep one large ingest batch from becoming one large statement.
WRITE_CHUNK = 500


async def stored_point_ids(conn, run_id: str, ids) -> set[str]:
    """Which of these client-assigned ids are already stored for the run."""
    wanted = [str(value) for value in dict.fromkeys(ids) if value]
    found: set[str] = set()
    for start in range(0, len(wanted), PAIR_CHUNK):
        chunk = wanted[start:start + PAIR_CHUNK]
        result = await conn.execute(
            select(Metric.point_id)
            .where(Metric.run_id == run_id, Metric.point_id.in_(chunk)))
        found.update(result.scalars().all())
    return found


def _payload(run_id: str, points, ids) -> list[dict]:
    out = []
    for index, (key, step, attempt, value, wall) in enumerate(points):
        point_id = ""
        if ids is not None and index < len(ids):
            point_id = str(ids[index] or "")
        out.append({"run_id": run_id, "key": key, "step": float(step),
                    "attempt": int(attempt), "wall": wall, "value": value,
                    "point_id": point_id})
    return out


async def _insert(conn, payload: list[dict]) -> None:
    for start in range(0, len(payload), WRITE_CHUNK):
        stmt = sqlite_insert(Metric).values(payload[start:start + WRITE_CHUNK])
        stmt = stmt.on_conflict_do_update(
            index_elements=[Metric.run_id, Metric.key, Metric.step,
                            Metric.attempt],
            set_={"wall": stmt.excluded.wall, "value": stmt.excluded.value})
        await conn.execute(stmt)


async def log_points(conn, run_id: str, points, ids=None) -> int:
    """Write `(key, step, attempt, value, wall)` tuples.

    `attempt` separates a repeated step from the original measurement. It is
    assigned by the writer, not here, because only the writer knows how many
    times it has seen that step.

    `ids` is an optional list aligned with `points`, each one a client-assigned
    id. A batch retried after its response was lost carries the same ids, so
    rows already written are skipped instead of becoming a second attempt.
    """
    payload = _payload(run_id, points, ids)
    if ids is not None:
        stored = await stored_point_ids(
            conn, run_id, [row["point_id"] for row in payload])
        if stored:
            payload = [row for row in payload
                       if not row["point_id"] or row["point_id"] not in stored]
    if not payload:
        return 0
    try:
        await _insert(conn, payload)
    except IntegrityError:
        if ids is None:
            raise
        # A concurrent request stored one of these ids between the check and
        # the insert. Re-read, drop the rows that are now present, retry once.
        stored = await stored_point_ids(
            conn, run_id, [row["point_id"] for row in payload])
        payload = [row for row in payload
                   if not row["point_id"] or row["point_id"] not in stored]
        if payload:
            await _insert(conn, payload)
    return len(payload)


async def keys(conn, run_id: str) -> list[str]:
    result = await conn.execute(
        select(Metric.key).where(Metric.run_id == run_id).distinct()
        .order_by(Metric.key))
    return list(result.scalars().all())


async def series(conn, run_id: str, key: str,
                 max_points: int = 1500) -> list[list]:
    """One series, bounded in both rows read and rows returned.

    LTTB needs the whole curve, so a series above the cap is sampled by SQL
    first. `stride` keeps roughly four candidates per returned point, then
    LTTB removes the rest. Reading every row and downsampling in Python cost
    hundreds of megabytes on a two-million-point run.
    """
    limit = max(3, min(int(max_points), MAX_POINTS))
    where = (Metric.run_id == run_id, Metric.key == key)
    total = (await conn.execute(
        select(func.count()).select_from(Metric).where(*where))).scalar_one()
    if total <= limit * 4:
        result = await conn.execute(
            select(Metric.step, Metric.value).where(*where)
            .order_by(Metric.step, Metric.attempt))
        return downsample([[step, value] for step, value in result.all()],
                          limit)

    stride = max(2, math.ceil(total / (limit * 4)))
    ordered = select(
        Metric.step, Metric.value,
        func.row_number().over(
            order_by=(Metric.step, Metric.attempt)).label("rn"),
    ).where(*where).subquery()
    result = await conn.execute(
        select(ordered.c.step, ordered.c.value)
        .where(or_(ordered.c.rn % stride == 1, ordered.c.rn == total))
        .order_by(ordered.c.rn))
    return downsample([[step, value] for step, value in result.all()], limit)


async def series_map(conn, run_id: str, wanted: list[str],
                     max_points: int = 1500) -> dict[str, list[list]]:
    """Several series, one bounded query per key.

    A single `WHERE key IN (...)` query reads every row of every requested
    key into memory before any downsampling happens. Per-key queries keep the
    peak at one series, which is what the dashboard draws anyway.
    """
    keys = list(dict.fromkeys(wanted))[:MAX_KEYS]
    out: dict[str, list[list]] = {key: [] for key in keys}
    for key in keys:
        out[key] = await series(conn, run_id, key, max_points)
    return out


async def max_step(conn, run_id: str) -> float | None:
    return (await conn.execute(
        select(func.max(Metric.step)).where(Metric.run_id == run_id))).scalar()


async def last_row(conn, run_id: str,
                   key: str) -> tuple[float, float | None] | None:
    """The highest step and attempt for one key, including a null value."""
    found = (await conn.execute(
        select(Metric.step, Metric.value)
        .where(Metric.run_id == run_id, Metric.key == key)
        .order_by(Metric.step.desc(), Metric.attempt.desc()).limit(1))).first()
    return (found[0], found[1]) if found else None


async def last_values(conn, run_id: str) -> dict[str, tuple[float, float | None]]:
    """Latest value per key, where latest means highest step then attempt."""
    out: dict[str, tuple[float, float | None]] = {}
    for key in await keys(conn, run_id):
        found = await last_row(conn, run_id, key)
        if found is not None:
            out[key] = found
    return out


async def last_measured(conn, run_id: str, key: str) -> tuple[float, float] | None:
    """Latest step that actually carries a number, skipping crash rows."""
    found = (await conn.execute(
        select(Metric.step, Metric.value)
        .where(Metric.run_id == run_id, Metric.key == key,
               Metric.value.is_not(None))
        .order_by(Metric.step.desc(), Metric.attempt.desc()).limit(1))).first()
    return (found[0], found[1]) if found else None


async def best(conn, run_id: str, key: str) -> float | None:
    return (await conn.execute(
        select(func.max(Metric.value))
        .where(Metric.run_id == run_id, Metric.key == key))).scalar()


async def measured_for(conn, run_id: str,
                       pairs) -> set[tuple[str, float, float | None]]:
    """Existing `(key, step, value)` rows for the pairs an import is about.

    Importing used to load every point of the run into a set. A run with
    millions of points made the dedupe set larger than the file being
    imported; asking only for the incoming `(key, step)` pairs keeps it
    proportional to the file.
    """
    wanted = list(dict.fromkeys(
        (str(key), float(step)) for key, step in pairs))
    out: set[tuple[str, float, float | None]] = set()
    for start in range(0, len(wanted), PAIR_CHUNK):
        chunk = wanted[start:start + PAIR_CHUNK]
        result = await conn.execute(
            select(Metric.key, Metric.step, Metric.value)
            .where(Metric.run_id == run_id,
                   tuple_(Metric.key, Metric.step).in_(chunk)))
        out.update((key, step, value) for key, step, value in result.all())
    return out


async def counts_for(conn, run_id: str, pairs) -> dict[tuple[str, float], int]:
    """Attempt counts for the `(key, step)` pairs in one incoming batch."""
    wanted = list(dict.fromkeys(
        (str(key), float(step)) for key, step in pairs))
    out: dict[tuple[str, float], int] = {}
    for start in range(0, len(wanted), PAIR_CHUNK):
        chunk = wanted[start:start + PAIR_CHUNK]
        result = await conn.execute(
            select(Metric.key, Metric.step, func.count().label("n"))
            .where(Metric.run_id == run_id,
                   tuple_(Metric.key, Metric.step).in_(chunk))
            .group_by(Metric.key, Metric.step))
        out.update({(key, step): n for key, step, n in result.all()})
    return out