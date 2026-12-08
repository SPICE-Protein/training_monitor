# SPDX-License-Identifier: AGPL-3.0-or-later

"""Async SQLite engine, sessions, and the two row helpers.

A single deployment serves several teams, so every row that belongs to a
project carries `project_id`, and every query that can be reached from the
network filters on it. `runs` uses a uuid primary key with a
`(project_id, key)` uniqueness constraint: the same run key may exist in
two projects, and renaming a run must not move its metrics.

One `AsyncSession` belongs to one request or one background task; nothing is
shared across tasks. The engine uses `NullPool` so a connection is opened per
checkout and closed on release. That costs a little and keeps connections
from being cached across event loops, so a test process that runs several
short-lived loops over the same file never hands a dead connection to the
next one.
"""
from __future__ import annotations

import asyncio
import os
import threading

from sqlalchemy import event, inspect, select, text
from sqlalchemy.engine.url import URL
from sqlalchemy.ext.asyncio import (AsyncEngine, AsyncSession,
                                    async_sessionmaker, create_async_engine)
from sqlalchemy.pool import NullPool

from .models import Base

_ENGINES: dict[str, AsyncEngine] = {}
_FACTORIES: dict[str, async_sessionmaker[AsyncSession]] = {}


def _set_pragmas(dbapi_connection, _record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    # `NullPool` opens one connection per request, so an unbounded page cache
    # multiplies under concurrency. Eight MiB is enough for the hot pages of
    # this schema and keeps a small instance predictable.
    cursor.execute("PRAGMA cache_size=-8192")
    # Large GROUP BY and window queries spill to disk instead of growing the
    # process. The database is on local SSD, so the trade is a little I/O for
    # a much lower peak.
    cursor.execute("PRAGMA temp_store=FILE")
    cursor.execute("PRAGMA journal_size_limit=67108864")
    cursor.close()


def engine_for(path: str) -> AsyncEngine:
    """The one engine for a database file, created on first use."""
    key = os.path.abspath(path)
    engine = _ENGINES.get(key)
    if engine is None:
        os.makedirs(os.path.dirname(key), exist_ok=True)
        engine = create_async_engine(
            URL.create("sqlite+aiosqlite", database=key),
            connect_args={"timeout": 30},
            poolclass=NullPool,
        )
        event.listens_for(engine.sync_engine, "connect")(_set_pragmas)
        _ENGINES[key] = engine
    return engine


def session_factory(path: str) -> async_sessionmaker[AsyncSession]:
    key = os.path.abspath(path)
    factory = _FACTORIES.get(key)
    if factory is None:
        factory = async_sessionmaker(engine_for(path), expire_on_commit=False)
        _FACTORIES[key] = factory
    return factory


def connect(path: str) -> AsyncSession:
    """A fresh session. The caller commits, rolls back and closes it."""
    return session_factory(path)()


def select_rows(model):
    """`SELECT` every column of a model, labelled by column name.

    Selecting the attributes of a mapped class would key each result row by
    the class name; the API returns dicts with column keys, so the table is
    the right thing to select.
    """
    return select(*model.__table__.c)


def row(result) -> dict | None:
    """One row as a plain dict, from a result or from a row already fetched."""
    if result is None:
        return None
    if hasattr(result, "_mapping"):
        return dict(result._mapping)
    found = result.first()
    return None if found is None else dict(found._mapping)


def rows(result) -> list[dict]:
    if isinstance(result, list):
        return [dict(item._mapping) if hasattr(item, "_mapping") else dict(item)
                for item in result]
    return [dict(r._mapping) for r in result]


async def init(path: str) -> None:
    """Create missing tables, then patch the one column old files lack."""
    engine = engine_for(path)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        columns = await conn.run_sync(
            lambda sync: {c["name"] for c in inspect(sync).get_columns("users")}
        )
        if "disabled" not in columns:
            # The only DDL statements outside the models: an existing database
            # predates these columns, and `create_all` does not alter tables.
            await conn.execute(text(
                "ALTER TABLE users ADD COLUMN disabled INTEGER NOT NULL "
                "DEFAULT 0"))
        trial_columns = await conn.run_sync(
            lambda sync: {c["name"] for c in
                          inspect(sync).get_columns("sweep_trials")})
        if "rung" not in trial_columns:
            await conn.execute(text(
                "ALTER TABLE sweep_trials ADD COLUMN rung INTEGER NOT NULL "
                "DEFAULT 0"))
        if "resource" not in trial_columns:
            await conn.execute(text(
                "ALTER TABLE sweep_trials ADD COLUMN resource INTEGER"))
        # Pruning looks trials up by the run a heartbeat names.
        await conn.execute(text(
            "CREATE INDEX IF NOT EXISTS sweep_trials_run "
            "ON sweep_trials (run_id)"))
        metric_columns = await conn.run_sync(
            lambda sync: {c["name"] for c in
                          inspect(sync).get_columns("metrics")})
        if "point_id" not in metric_columns:
            await conn.execute(text(
                "ALTER TABLE metrics ADD COLUMN point_id TEXT NOT NULL "
                "DEFAULT ''"))
        # Old rows share the empty id; only client-assigned ids are unique.
        await conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS metrics_point "
            "ON metrics (run_id, point_id) WHERE point_id != ''"))
        dv_columns = await conn.run_sync(
            lambda sync: {c["name"] for c in
                          inspect(sync).get_columns("dataset_versions")})
        if "external_uri" not in dv_columns:
            await conn.execute(text(
                "ALTER TABLE dataset_versions ADD COLUMN external_uri TEXT "
                "NOT NULL DEFAULT ''"))
        if "stats" not in dv_columns:
            await conn.execute(text(
                "ALTER TABLE dataset_versions ADD COLUMN stats TEXT "
                "NOT NULL DEFAULT '{}'"))


def init_sync(path: str) -> None:
    """Run `init` from synchronous code, such as an app factory.

    Called inside a running loop (an async test, say), the work moves to its
    own thread so the caller is never blocked and no second loop is created
    on top of the first. `NullPool` makes the engine safe to use from more
    than one loop.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(init(path))
        return
    worker = threading.Thread(target=lambda: asyncio.run(init(path)),
                              name="db-init")
    worker.start()
    worker.join()


async def dispose(path: str) -> None:
    key = os.path.abspath(path)
    engine = _ENGINES.pop(key, None)
    _FACTORIES.pop(key, None)
    if engine is not None:
        await engine.dispose()


async def dispose_all() -> None:
    for key in list(_ENGINES):
        await dispose(key)