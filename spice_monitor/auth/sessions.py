# SPDX-License-Identifier: AGPL-3.0-or-later

"""Login sessions and API tokens.

Both are stored as sha256 of the presented secret: a database leak does not
hand out working credentials. API tokens look like `spice_<prefix>_<secret>`;
the prefix is only for telling tokens apart in the UI.
"""
from __future__ import annotations

import hashlib
import secrets
import time
import uuid

from sqlalchemy import delete as sql_delete
from sqlalchemy import select, update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..store.db import row as as_row, rows as as_rows
from ..store.models import ApiToken, AuthSession, User

SESSION_TTL = 14 * 86400
SCOPES = ("read", "write", "ingest", "exec")


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ sessions
async def create_session(conn, user_id: str, user_agent: str = "", ip: str = "",
                         ttl: int = SESSION_TTL) -> str:
    secret = secrets.token_urlsafe(32)
    now = time.time()
    await conn.execute(sqlite_insert(AuthSession).values(
        id=uuid.uuid4().hex, user_id=user_id, token_hash=_hash(secret),
        created_at=now, expires_at=now + ttl, user_agent=user_agent[:300],
        ip=ip[:64]))
    return secret


async def session_user(conn, secret: str) -> dict | None:
    if not secret:
        return None
    found = as_row(await conn.execute(
        select(AuthSession.id.label("session_id"), AuthSession.expires_at,
               *User.__table__.c)
        .select_from(AuthSession.__table__.join(
            User.__table__, User.id == AuthSession.user_id))
        .where(AuthSession.token_hash == _hash(secret))))
    if found is None or found["expires_at"] < time.time():
        return None
    if found["disabled"]:
        return None
    return found


async def drop_session(conn, secret: str) -> None:
    await conn.execute(sql_delete(AuthSession).where(
        AuthSession.token_hash == _hash(secret)))


async def drop_all_sessions(conn, user_id: str) -> None:
    await conn.execute(sql_delete(AuthSession).where(
        AuthSession.user_id == user_id))


async def purge_expired(conn) -> None:
    await conn.execute(sql_delete(AuthSession).where(
        AuthSession.expires_at < time.time()))


# -------------------------------------------------------------------- tokens
async def create_token(conn, user_id: str, name: str, scopes: list[str],
                       project_id: str | None = None, ttl: int | None = None
                       ) -> tuple[str, str]:
    """Returns (token_id, plaintext). The plaintext is shown once and never
    stored."""
    wanted = [s for s in scopes if s in SCOPES] or ["read"]
    prefix = secrets.token_hex(4)
    secret = secrets.token_urlsafe(24)
    plaintext = f"spice_{prefix}_{secret}"
    token_id = uuid.uuid4().hex
    now = time.time()
    await conn.execute(sqlite_insert(ApiToken).values(
        id=token_id, user_id=user_id, name=name[:120],
        token_hash=_hash(plaintext), prefix=prefix, scopes=",".join(wanted),
        project_id=project_id, created_at=now,
        expires_at=now + ttl if ttl else None))
    return token_id, plaintext


async def token_row(conn, plaintext: str) -> dict | None:
    if not plaintext.startswith("spice_"):
        return None
    found = as_row(await conn.execute(
        select(ApiToken.__table__).where(
            ApiToken.token_hash == _hash(plaintext))))
    if found is None or found["revoked_at"]:
        return None
    if found["expires_at"] and found["expires_at"] < time.time():
        return None
    await conn.execute(sql_update(ApiToken).where(ApiToken.id == found["id"])
                       .values(last_used_at=time.time()))
    found["scopes"] = [s for s in found["scopes"].split(",") if s]
    return found


async def list_tokens(conn, user_id: str) -> list[dict]:
    result = await conn.execute(
        select(ApiToken.id, ApiToken.name, ApiToken.prefix, ApiToken.scopes,
               ApiToken.project_id, ApiToken.created_at, ApiToken.last_used_at,
               ApiToken.expires_at, ApiToken.revoked_at)
        .where(ApiToken.user_id == user_id)
        .order_by(ApiToken.created_at.desc()))
    out = as_rows(result)
    for token in out:
        # Stored as "read,write"; the browser renders a list.
        token["scopes"] = [s for s in (token["scopes"] or "").split(",") if s]
    return out


async def revoke_token(conn, user_id: str, token_id: str) -> bool:
    result = await conn.execute(
        sql_update(ApiToken)
        .where(ApiToken.id == token_id, ApiToken.user_id == user_id)
        .values(revoked_at=time.time()))
    return result.rowcount > 0