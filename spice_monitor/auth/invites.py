# SPDX-License-Identifier: AGPL-3.0-or-later

"""One-shot invitation codes.

An account is created only with a code an administrator issued; there is no
open sign-up. The code is shown once and only its sha256 is stored, like API
tokens. Redemption is a conditional UPDATE, so two registrations racing on
the same code cannot both win.
"""
from __future__ import annotations

import hashlib
import secrets
import time
import uuid

from sqlalchemy import select, update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..store.db import row as as_row, rows as as_rows
from ..store.models import Invite

INVITE_TTL_DAYS = 7


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().encode("utf-8")).hexdigest()


async def create_invite(conn, created_by: str, email: str | None = None,
                        note: str = "", ttl_days: int | None = INVITE_TTL_DAYS
                        ) -> tuple[str, str]:
    """Returns (invite_id, code). The code is never stored in clear."""
    prefix = secrets.token_hex(4)
    code = f"spice_inv_{prefix}_{secrets.token_urlsafe(18)}"
    invite_id = uuid.uuid4().hex
    now = time.time()
    await conn.execute(sqlite_insert(Invite).values(
        id=invite_id, code_hash=_hash(code), prefix=prefix,
        email=(email or "").strip().lower() or None, note=note[:200],
        created_by=created_by, created_at=now,
        expires_at=now + ttl_days * 86400 if ttl_days else None))
    return invite_id, code


def status(item: dict) -> str:
    if item["revoked_at"]:
        return "revoked"
    if item["used_by"]:
        return "used"
    if item["expires_at"] and item["expires_at"] < time.time():
        return "expired"
    return "pending"


async def find_invite(conn, code: str) -> dict | None:
    if not code.startswith("spice_inv_"):
        return None
    return as_row(await conn.execute(
        select(Invite.__table__).where(Invite.code_hash == _hash(code))))


async def claim_invite(conn, code: str, user_id: str) -> bool:
    """Bind the code to a user. False means it was already used, expired or
    revoked (including by a concurrent registration)."""
    now = time.time()
    result = await conn.execute(
        sql_update(Invite)
        .where(Invite.code_hash == _hash(code),
               Invite.used_by.is_(None),
               Invite.revoked_at.is_(None),
               (Invite.expires_at.is_(None)) | (Invite.expires_at > now))
        .values(used_by=user_id, used_at=now))
    return result.rowcount > 0


async def list_invites(conn) -> list[dict]:
    result = await conn.execute(
        select(Invite.id, Invite.prefix, Invite.email, Invite.note,
               Invite.created_by, Invite.created_at, Invite.expires_at,
               Invite.used_by, Invite.used_at, Invite.revoked_at)
        .order_by(Invite.created_at.desc()))
    out = as_rows(result)
    for item in out:
        item["status"] = status(item)
    return out


async def revoke_invite(conn, invite_id: str) -> bool:
    result = await conn.execute(
        sql_update(Invite)
        .where(Invite.id == invite_id, Invite.used_by.is_(None),
               Invite.revoked_at.is_(None))
        .values(revoked_at=time.time()))
    return result.rowcount > 0