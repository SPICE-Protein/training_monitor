# SPDX-License-Identifier: AGPL-3.0-or-later

"""Who did what, kept next to the data.

Rows are written in the same transaction as the change they describe, so a
rolled-back action leaves no audit entry and a committed one cannot lose it.
`detail` is short JSON or plain text; credentials never go in it.
"""
from __future__ import annotations

import json
import time

from sqlalchemy import insert, select

from .db import rows
from .models import Audit, User

MAX_DETAIL = 2000


async def write(conn, user_id: str | None, action: str, target: str = "",
                detail: dict | str | None = None,
                created_at: float | None = None) -> int:
    if isinstance(detail, (dict, list)):
        text = json.dumps(detail, separators=(",", ":"))
    else:
        text = str(detail or "")
    result = await conn.execute(insert(Audit).values(
        user_id=user_id, action=action[:120], target=(target or "")[:300],
        detail=text[:MAX_DETAIL],
        created_at=created_at if created_at is not None else time.time()))
    return int(result.lastrowid or 0)


async def list_events(conn, limit: int = 200, action: str = "",
                      user_id: str = "", before_id: int | None = None) -> list[dict]:
    stmt = (select(*Audit.__table__.c, User.email.label("user_email"))
            .select_from(Audit.__table__.outerjoin(
                User.__table__, User.id == Audit.user_id)))
    if action:
        stmt = stmt.where(Audit.action.like(f"{action}%"))
    if user_id:
        stmt = stmt.where(Audit.user_id == user_id)
    if before_id is not None:
        stmt = stmt.where(Audit.id < before_id)
    result = await conn.execute(
        stmt.order_by(Audit.id.desc()).limit(max(1, min(limit, 1000))))
    return rows(result)