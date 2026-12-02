# SPDX-License-Identifier: AGPL-3.0-or-later

"""Shared setup for the tests.

The store layer is async, so a test that seeds rows or reads them back has
two shapes. A store-level test is a coroutine and awaits the session it
opened. A test that drives the HTTP API through `TestClient` cannot await
anything, so it uses the small synchronous helpers here, each of which runs
one short loop of its own. `NullPool` makes that safe: no connection is
cached across loops.
"""
from __future__ import annotations

import asyncio
import threading

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from spice_monitor.store.db import connect, init_sync, row as as_row, \
    rows as as_rows


def run(coro):
    """Run one coroutine from synchronous test code.

    Inside an async test this moves to its own thread, so a helper can be
    called from either kind of test without nesting event loops.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    box: dict = {}

    def worker():
        try:
            box["value"] = asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001 - re-raised on the caller
            box["error"] = exc

    thread = threading.Thread(target=worker, name="test-db")
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def init_db(path: str) -> None:
    init_sync(path)


def add(db_path: str, model, **values) -> None:
    """Insert one row through the ORM, from a synchronous test."""

    async def go():
        async with connect(db_path) as conn:
            await conn.execute(sqlite_insert(model).values(**values))
            await conn.commit()

    run(go())


def fetch(db_path: str, stmt) -> list[dict]:
    async def go():
        async with connect(db_path) as conn:
            return as_rows(await conn.execute(stmt))

    return run(go())


def first(db_path: str, stmt) -> dict | None:
    async def go():
        async with connect(db_path) as conn:
            return as_row(await conn.execute(stmt))

    return run(go())


def count(db_path: str, model, *where) -> int:
    async def go():
        async with connect(db_path) as conn:
            return (await conn.execute(
                select(func.count()).select_from(model).where(*where)
            )).scalar_one()

    return run(go())


def update(db_path: str, model, values: dict, *where) -> None:
    from sqlalchemy import update as sql_update

    async def go():
        async with connect(db_path) as conn:
            await conn.execute(sql_update(model).where(*where).values(**values))
            await conn.commit()

    run(go())