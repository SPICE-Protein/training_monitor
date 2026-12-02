# SPDX-License-Identifier: AGPL-3.0-or-later

"""Organisations and their membership rows."""
from __future__ import annotations

from sqlalchemy import func, select, update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import row as as_row, rows as as_rows, select_rows
from .models import Org, OrgMember, User


async def visible(conn, user_id: str | None, is_admin: bool) -> list[dict]:
    """Organisations the principal may see, with a member count for the list."""
    member_count = (select(func.count()).select_from(OrgMember)
                    .where(OrgMember.org_id == Org.id).scalar_subquery())
    stmt = (select(*Org.__table__.c, member_count.label("members"))
            .order_by(Org.created_at))
    if not (is_admin and user_id):
        stmt = stmt.where(Org.id.in_(
            select(OrgMember.org_id).where(OrgMember.user_id == user_id)))
    return as_rows(await conn.execute(stmt))


async def get(conn, org_id: str) -> dict | None:
    return as_row(await conn.execute(
        select_rows(Org).where(Org.id == org_id)))


async def create(conn, org_id: str, slug: str, name: str,
                 created_at: float) -> None:
    await conn.execute(sqlite_insert(Org).values(
        id=org_id, slug=slug, name=name, created_at=created_at))


async def rename(conn, org_id: str, name: str) -> None:
    await conn.execute(sql_update(Org).where(Org.id == org_id)
                       .values(name=name))


async def members(conn, org_id: str) -> list[dict]:
    result = await conn.execute(
        select(User.id, User.email, User.name, OrgMember.role)
        .select_from(OrgMember.__table__.join(
            User.__table__, User.id == OrgMember.user_id))
        .where(OrgMember.org_id == org_id)
        .order_by(User.email))
    return as_rows(result)