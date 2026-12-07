# SPDX-License-Identifier: AGPL-3.0-or-later

"""Server-level settings, one JSON document per key.

Only administrators change these (SMTP today). They belong to the deployment,
not to one project, so they live beside the database instead of in a project
config; a secret like the SMTP password is stored once and never returned by
the API.
"""
from __future__ import annotations

import json
import time

from sqlalchemy import delete as sql_delete
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .models import Setting


async def get(conn, key: str, default=None):
    value = (await conn.execute(
        select(Setting.value).where(Setting.key == key))).scalar_one_or_none()
    if value is None:
        return default
    try:
        return json.loads(value)
    except ValueError:
        return default


async def put(conn, key: str, value) -> None:
    stmt = sqlite_insert(Setting).values(
        key=key, value=json.dumps(value), updated_at=time.time())
    await conn.execute(stmt.on_conflict_do_update(
        index_elements=[Setting.key],
        set_={"value": stmt.excluded.value,
              "updated_at": stmt.excluded.updated_at}))


async def drop(conn, key: str) -> None:
    """Remove a short-lived document, such as a pending OAuth state."""
    await conn.execute(sql_delete(Setting).where(Setting.key == key))