# SPDX-License-Identifier: AGPL-3.0-or-later

"""Rows for media logged against a run; the bytes live in `store.blobs`."""
from __future__ import annotations

import time
import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import row, rows, select_rows
from .models import Media

SUMMARY = (Media.id, Media.key, Media.step, Media.mime, Media.size,
           Media.sha256, Media.created_at)


async def log(conn, run_id: str, key: str, step: float, mime: str, sha: str,
              size: int) -> str:
    media_id = uuid.uuid4().hex
    await conn.execute(sqlite_insert(Media).values(
        id=media_id, run_id=run_id, key=key, step=step, mime=mime, sha256=sha,
        size=size, created_at=time.time()))
    return media_id


async def latest(conn, run_id: str, key: str | None = None,
                 limit: int = 50) -> list[dict]:
    """Newest first, so a panel can show the last figure without scanning."""
    stmt = select(*SUMMARY).where(Media.run_id == run_id)
    if key:
        stmt = stmt.where(Media.key == key)
    result = await conn.execute(
        stmt.order_by(Media.step.desc(), Media.created_at.desc()).limit(limit))
    return rows(result)


async def get(conn, media_id: str) -> dict | None:
    return row(await conn.execute(select_rows(Media).where(Media.id == media_id)))


async def keys(conn, run_id: str) -> list[str]:
    result = await conn.execute(
        select(Media.key, func.count().label("n")).where(Media.run_id == run_id)
        .group_by(Media.key).order_by(Media.key))
    return [key for key, _ in result.all()]