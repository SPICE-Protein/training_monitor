# SPDX-License-Identifier: AGPL-3.0-or-later

"""Organisations and organisation membership."""
from __future__ import annotations
import time
import uuid
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...store import audit as audit_store, orgs as orgs_store, users as users_store
from .schemas import MemberIn, OrgIn, OrgPatch
from .access import db, principal

router = APIRouter()

# -------------------------------------------------------------------- orgs
@router.get("/orgs")
async def list_orgs(who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    return {"orgs": await orgs_store.visible(conn, who.user_id, who.is_admin)}


@router.post("/orgs", status_code=201)
async def create_org(body: OrgIn, who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    if who.user_id is None or who.token_project:
        raise HTTPException(403, "organisations need a signed-in user")
    org_id = uuid.uuid4().hex
    try:
        await orgs_store.create(conn, org_id, body.slug.lower(), body.name,
                               time.time())
    except IntegrityError as exc:
        raise HTTPException(409, "slug already used") from exc
    await rbac.set_org_member(conn, org_id, who.user_id, "owner")
    await audit_store.write(conn, who.user_id, "org.create", org_id,
                            {"slug": body.slug.lower(), "name": body.name})
    await conn.commit()
    return {"id": org_id, "slug": body.slug.lower(), "name": body.name}


@router.patch("/orgs/{org_id}")
async def rename_org(org_id: str, body: OrgPatch,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    """Rename a lab. Its slug is identity, so it does not move."""
    if not await rbac.org_allows(conn, who, org_id, "manage"):
        raise HTTPException(404, "org not found")
    row = await orgs_store.get(conn, org_id)
    if row is None:
        raise HTTPException(404, "org not found")
    name = (body.name.strip() if body.name is not None else row["name"])
    if not name:
        raise HTTPException(400, "name cannot be empty")
    await orgs_store.rename(conn, org_id, name[:120])
    await audit_store.write(conn, who.user_id, "org.rename", org_id,
                            {"from": row["name"], "to": name[:120]})
    await conn.commit()
    return {"id": org_id, "slug": row["slug"], "name": name[:120]}


@router.get("/orgs/{org_id}/members")
async def org_members(org_id: str, who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    if not await rbac.org_allows(conn, who, org_id, "read"):
        raise HTTPException(404, "org not found")
    return {"members": await orgs_store.members(conn, org_id)}


@router.post("/orgs/{org_id}/members", status_code=201)
async def add_org_member(org_id: str, body: MemberIn,
                         who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    if not await rbac.org_allows(conn, who, org_id, "manage"):
        raise HTTPException(404, "org not found")
    user = await users_store.find_by_email(conn, body.email)
    if user is None:
        raise HTTPException(404, "no user with that email")
    if body.role not in ("owner", "admin", "member"):
        raise HTTPException(400, "role must be owner, admin or member")
    await rbac.set_org_member(conn, org_id, user["id"], body.role)
    await audit_store.write(conn, who.user_id, "org.member_add", org_id,
                            {"user_id": user["id"], "email": body.email,
                             "role": body.role})
    await conn.commit()
    return {"ok": True}


@router.delete("/orgs/{org_id}/members/{user_id}")
async def remove_org_member(org_id: str, user_id: str,
                            who: rbac.Principal = Depends(principal),
                            conn: AsyncSession = Depends(db)):
    if not await rbac.org_allows(conn, who, org_id, "manage"):
        raise HTTPException(404, "org not found")
    await rbac.drop_org_member(conn, org_id, user_id)
    await audit_store.write(conn, who.user_id, "org.member_remove", org_id,
                            {"user_id": user_id})
    await conn.commit()
    return {"ok": True}
