# SPDX-License-Identifier: AGPL-3.0-or-later

"""Saved dashboard layouts, one JSON document per `(project, name)`."""
from __future__ import annotations

import json
import time

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import row as as_row, rows as as_rows
from .models import Layout


async def list_layouts(conn, project_id: str) -> list[dict]:
    result = await conn.execute(
        select(Layout.name, Layout.updated_at)
        .where(Layout.project_id == project_id))
    return as_rows(result)


async def get(conn, project_id: str, name: str) -> dict | None:
    raw = (await conn.execute(
        select(Layout.doc).where(Layout.project_id == project_id,
                                 Layout.name == name))).scalar_one_or_none()
    if raw is None:
        return None
    try:
        return {"doc": json.loads(raw)}
    except ValueError:
        return {"doc": {}}


async def put(conn, project_id: str, name: str, doc: dict) -> None:
    stmt = sqlite_insert(Layout).values(
        project_id=project_id, name=name, doc=json.dumps(doc),
        updated_at=time.time())
    await conn.execute(stmt.on_conflict_do_update(
        index_elements=[Layout.project_id, Layout.name],
        set_={"doc": stmt.excluded.doc,
              "updated_at": stmt.excluded.updated_at}))