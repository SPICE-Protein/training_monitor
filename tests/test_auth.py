# SPDX-License-Identifier: AGPL-3.0-or-later

import time

from sqlalchemy import select

from spice_monitor.auth import rbac, sessions
from spice_monitor.auth.passwords import hash_password, verify_password
from spice_monitor.store import db
from spice_monitor.store.models import (ApiToken, Org, OrgMember, Project,
                                        ProjectMember, User)


def test_password_roundtrip_and_wrong_password():
    stored = hash_password("correct horse")
    assert verify_password("correct horse", stored)
    assert not verify_password("wrong", stored)
    assert not verify_password("correct horse", "garbage")


async def _open(tmp_path):
    path = str(tmp_path / "m.db")
    await db.init(path)
    conn = db.connect(path)
    await conn.execute(User.__table__.insert().values(
        id="u", email="a@b", password_hash="x", created_at=time.time()))
    await conn.commit()
    return conn


async def test_session_expires_and_drops(tmp_path):
    async with await _open(tmp_path) as conn:
        secret = await sessions.create_session(conn, "u", ttl=60)
        await conn.commit()
        assert (await sessions.session_user(conn, secret))["id"] == "u"
        await sessions.drop_session(conn, secret)
        await conn.commit()
        assert await sessions.session_user(conn, secret) is None


async def test_tokens_are_hashed_and_revocable(tmp_path):
    async with await _open(tmp_path) as conn:
        token_id, plaintext = await sessions.create_token(
            conn, "u", "kernel", ["ingest"], project_id="p1")
        await conn.commit()
        assert plaintext.startswith("spice_")
        stored = (await conn.execute(
            select(ApiToken.token_hash)
            .where(ApiToken.id == token_id))).scalar_one()
        assert plaintext not in stored
        row = await sessions.token_row(conn, plaintext)
        assert row["scopes"] == ["ingest"] and row["project_id"] == "p1"
        listed = (await sessions.list_tokens(conn, "u"))[0]
        assert listed["scopes"] == ["ingest"]   # the page calls .join on this
        assert await sessions.revoke_token(conn, "u", token_id)
        await conn.commit()
        assert await sessions.token_row(conn, plaintext) is None


async def _project(conn, role="member", pm_role=None):
    await conn.execute(Org.__table__.insert().values(
        id="o", slug="o", name="o", created_at=0))
    await conn.execute(Project.__table__.insert().values([
        {"id": "p1", "org_id": "o", "slug": "p1", "name": "p1", "created_at": 0},
        {"id": "p2", "org_id": "o", "slug": "p2", "name": "p2", "created_at": 0},
    ]))
    await conn.execute(OrgMember.__table__.insert().values(
        org_id="o", user_id="u", role=role))
    if pm_role:
        await conn.execute(ProjectMember.__table__.insert().values(
            project_id="p1", user_id="u", role=pm_role))
    await conn.commit()


async def test_roles_gate_read_and_write(tmp_path):
    async with await _open(tmp_path) as conn:
        await _project(conn, role="member")
        who = rbac.Principal(user_id="u")
        assert await rbac.allows(conn, who, "p1", "read")
        assert await rbac.allows(conn, who, "p1", "write")
        assert not await rbac.allows(conn, who, "p1", "manage")


async def test_project_member_overrides_org_role(tmp_path):
    async with await _open(tmp_path) as conn:
        await _project(conn, role="admin", pm_role="viewer")
        who = rbac.Principal(user_id="u")
        assert await rbac.allows(conn, who, "p1", "read")
        assert not await rbac.allows(conn, who, "p1", "write")
        assert await rbac.allows(conn, who, "p2", "manage")


async def test_token_project_binding_and_scope(tmp_path):
    async with await _open(tmp_path) as conn:
        await _project(conn, role="member")
        who = rbac.Principal(user_id="u", scopes={"ingest"},
                             token_project="p1")
        assert await rbac.allows(conn, who, "p1", "ingest")
        assert not await rbac.allows(conn, who, "p1", "read")
        assert not await rbac.allows(conn, who, "p2", "ingest")