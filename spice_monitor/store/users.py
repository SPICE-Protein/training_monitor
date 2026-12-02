# SPDX-License-Identifier: AGPL-3.0-or-later

"""Accounts. Passwords are stored as a hash by the caller, never here."""
from __future__ import annotations

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select, update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import row as as_row, rows as as_rows, select_rows
from .models import User

SUMMARY = (User.id, User.email, User.name, User.is_admin, User.last_login_at)
ADMIN = (User.id, User.email, User.name, User.is_admin, User.created_at,
         User.last_login_at)


async def find_by_email(conn, email: str) -> dict | None:
    """Case-insensitive lookup; addresses are stored as typed but compared lower."""
    return as_row(await conn.execute(
        select_rows(User).where(func.lower(User.email) == email.strip().lower())))


async def get(conn, user_id: str) -> dict | None:
    return as_row(await conn.execute(
        select_rows(User).where(User.id == user_id)))


async def summary(conn, user_id: str) -> dict | None:
    return as_row(await conn.execute(
        select(*SUMMARY).where(User.id == user_id)))


async def create(conn, user_id: str, email: str, name: str,
                 password_hash: str, created_at: float,
                 last_login_at: float | None = None,
                 is_admin: int = 0, disabled: bool = False) -> None:
    await conn.execute(sqlite_insert(User).values(
        id=user_id, email=email, name=name, password_hash=password_hash,
        is_admin=is_admin, disabled=1 if disabled else 0,
        created_at=created_at, last_login_at=last_login_at))


async def set_last_login(conn, user_id: str, when: float) -> None:
    await conn.execute(sql_update(User).where(User.id == user_id)
                       .values(last_login_at=when))


async def update_profile(conn, user_id: str, name: str, email: str) -> None:
    await conn.execute(sql_update(User).where(User.id == user_id)
                       .values(name=name, email=email))


async def set_password(conn, user_id: str, password_hash: str) -> None:
    await conn.execute(sql_update(User).where(User.id == user_id)
                       .values(password_hash=password_hash))


async def set_disabled(conn, user_id: str, disabled: bool) -> None:
    await conn.execute(sql_update(User).where(User.id == user_id)
                       .values(disabled=1 if disabled else 0))


async def set_admin(conn, user_id: str, is_admin: bool) -> None:
    await conn.execute(sql_update(User).where(User.id == user_id)
                       .values(is_admin=1 if is_admin else 0))


async def exists(conn, email: str) -> bool:
    found = (await conn.execute(
        select(User.id).where(
            func.lower(User.email) == email.strip().lower()))).first()
    return found is not None


async def another_with_email(conn, email: str, user_id: str) -> bool:
    """True when an account other than `user_id` already uses this address."""
    found = (await conn.execute(
        select(User.id).where(
            func.lower(User.email) == email.strip().lower(),
            User.id != user_id))).first()
    return found is not None


async def emails(conn) -> dict[str, str]:
    """Every `id -> email`, which the invite list decorates itself with."""
    result = await conn.execute(select(User.id, User.email))
    return {user_id: email for user_id, email in result.all()}


async def list_users(conn) -> list[dict]:
    result = await conn.execute(
        select(*ADMIN).order_by(User.created_at.desc()))
    out = as_rows(result)
    for item in out:
        item["is_admin"] = bool(item["is_admin"])
    return out


async def all_rows(conn) -> list[dict]:
    """Every account, for SCIM's list endpoint."""
    result = await conn.execute(select_rows(User).order_by(User.created_at))
    return as_rows(result)


async def delete(conn, user_id: str) -> None:
    await conn.execute(sql_delete(User).where(User.id == user_id))