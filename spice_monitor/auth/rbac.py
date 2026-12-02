# SPDX-License-Identifier: AGPL-3.0-or-later

"""Who may do what, per organisation and per project.

Org roles are `owner`, `admin`, `member`. A project can carry its own
membership (`viewer`, `editor`) for people outside the org. A project member
row overrides the org role, which is how a guest gets exactly one project.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..store.db import rows as as_rows
from ..store.models import OrgMember, Project, ProjectMember, RunGrant, User

RANK = {"viewer": 1, "editor": 2, "member": 3, "admin": 4, "owner": 5}
# `ingest` is a write path with a narrow token; it still needs editor rights.
NEED = {"read": "viewer", "write": "editor", "ingest": "editor",
        "exec": "editor", "manage": "admin", "own": "owner"}


@dataclass
class Principal:
    user_id: str | None = None
    is_admin: bool = False
    scopes: set[str] | None = None     # None: a browser session, no scope gate
    token_project: str | None = None   # token bound to one project

    @property
    def anonymous(self) -> bool:
        return self.user_id is None

    def may(self, need: str) -> bool:
        """Token scopes narrow what a token can do; sessions are not scoped."""
        return self.scopes is None or need in self.scopes


async def org_role(conn, user_id: str, org_id: str) -> str | None:
    return (await conn.execute(
        select(OrgMember.role).where(OrgMember.org_id == org_id,
                                     OrgMember.user_id == user_id)
    )).scalar_one_or_none()


async def project_role(conn, user_id: str, project_id: str) -> str | None:
    found = (await conn.execute(
        select(ProjectMember.role.label("prole"),
               OrgMember.role.label("orole"))
        .select_from(
            Project.__table__.outerjoin(
                ProjectMember.__table__,
                and_(ProjectMember.project_id == Project.id,
                     ProjectMember.user_id == user_id))
            .outerjoin(
                OrgMember.__table__,
                and_(OrgMember.org_id == Project.org_id,
                     OrgMember.user_id == user_id)))
        .where(Project.id == project_id))).first()
    if found is None:
        return None
    return found[0] or found[1]


async def allows(conn, principal: Principal, project_id: str, need: str) -> bool:
    """True when this principal may perform `need` on the project."""
    if not principal.may(need):
        return False
    if principal.token_project and principal.token_project != project_id:
        return False
    if principal.is_admin and principal.user_id:
        return True
    if not principal.user_id:
        return False
    role = await project_role(conn, principal.user_id, project_id)
    if role is None:
        return False
    return RANK.get(role, 0) >= RANK[NEED[need]]


async def run_granted(conn, user_id: str, run_id: str) -> bool:
    found = (await conn.execute(
        select(RunGrant.id).where(RunGrant.run_id == run_id,
                                  RunGrant.user_id == user_id))).first()
    return found is not None


async def may_read_run(conn, principal: Principal, run: dict) -> bool:
    """Project read, or a grant on this one run.

    A grant carries read only: writes, ingests and exec still go through the
    project role, so sharing a run cannot become sharing the project.
    """
    if await allows(conn, principal, run["project_id"], "read"):
        return True
    if not principal.user_id or not principal.may("read"):
        return False
    if principal.token_project and principal.token_project != run["project_id"]:
        return False
    return await run_granted(conn, principal.user_id, run["id"])


async def share_run(conn, run_id: str, user_id: str,
                    created_by: str | None = None) -> None:
    await conn.execute(sqlite_insert(RunGrant).values(
        id=uuid.uuid4().hex, run_id=run_id, user_id=user_id,
        created_by=created_by, created_at=time.time())
        .on_conflict_do_nothing(index_elements=["run_id", "user_id"]))


async def unshare_run(conn, run_id: str, user_id: str) -> None:
    await conn.execute(delete(RunGrant).where(RunGrant.run_id == run_id,
                                              RunGrant.user_id == user_id))


async def run_shares(conn, run_id: str) -> list[dict]:
    result = await conn.execute(
        select(RunGrant.user_id, User.email, User.name,
               RunGrant.created_at)
        .join(User, User.id == RunGrant.user_id)
        .where(RunGrant.run_id == run_id)
        .order_by(User.email))
    return as_rows(result)


async def org_allows(conn, principal: Principal, org_id: str,
                     need: str) -> bool:
    if not principal.may(need):
        return False
    if principal.token_project:
        return False
    if principal.is_admin and principal.user_id:
        return True
    if not principal.user_id:
        return False
    role = await org_role(conn, principal.user_id, org_id)
    return role is not None and RANK.get(role, 0) >= RANK[NEED[need]]


async def visible_projects(conn, principal: Principal) -> list[dict]:
    """Every project this principal may read."""
    if principal.is_admin and principal.user_id:
        result = await conn.execute(
            select(Project.__table__).where(Project.archived == 0)
            .order_by(Project.created_at.desc()))
        return as_rows(result)
    if not principal.user_id:
        return []
    result = await conn.execute(
        select(Project.__table__)
        .select_from(
            Project.__table__.outerjoin(
                OrgMember.__table__,
                and_(OrgMember.org_id == Project.org_id,
                     OrgMember.user_id == principal.user_id))
            .outerjoin(
                ProjectMember.__table__,
                and_(ProjectMember.project_id == Project.id,
                     ProjectMember.user_id == principal.user_id)))
        .where(Project.archived == 0,
               or_(OrgMember.user_id.is_not(None),
                   ProjectMember.user_id.is_not(None)),
               or_(principal.token_project is None,
                   Project.id == principal.token_project))
        .order_by(Project.created_at.desc()))
    return as_rows(result)


async def set_org_member(conn, org_id: str, user_id: str, role: str) -> None:
    stmt = sqlite_insert(OrgMember).values(org_id=org_id, user_id=user_id,
                                           role=role)
    await conn.execute(stmt.on_conflict_do_update(
        index_elements=[OrgMember.org_id, OrgMember.user_id],
        set_={"role": stmt.excluded.role}))


async def drop_org_member(conn, org_id: str, user_id: str) -> None:
    await conn.execute(delete(OrgMember).where(
        OrgMember.org_id == org_id, OrgMember.user_id == user_id))


async def set_project_member(conn, project_id: str, user_id: str,
                             role: str) -> None:
    stmt = sqlite_insert(ProjectMember).values(
        project_id=project_id, user_id=user_id, role=role)
    await conn.execute(stmt.on_conflict_do_update(
        index_elements=[ProjectMember.project_id, ProjectMember.user_id],
        set_={"role": stmt.excluded.role}))


async def drop_project_member(conn, project_id: str, user_id: str) -> None:
    await conn.execute(delete(ProjectMember).where(
        ProjectMember.project_id == project_id,
        ProjectMember.user_id == user_id))