# SPDX-License-Identifier: AGPL-3.0-or-later

"""SCIM 2.0 provisioning for identity providers.

An identity provider that speaks SCIM can create people when they join the
company and deactivate them when they leave, without an administrator
clicking through this UI. The endpoint is separate from `/api/v1` because
the protocol has its own envelope, error shape and authentication: one
long-lived bearer token from `SPICE_SCIM_TOKEN`, compared in constant time.
When that variable is unset the routes answer 404, so an unconfigured
deployment looks like it has no SCIM at all.

Users map one-to-one onto `users`; deactivating sets `disabled` and drops
every session and API token, which is the same thing the UI does. Groups
map onto organisations: a group is an org and its members are org members,
so SCIM provisioning and the browser stay consistent.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.passwords import hash_password
from ..store import audit as audit_store
from ..store import orgs as orgs_store
from ..store import users as users_store
from ..store.db import connect, row as as_row
from ..store.models import (ApiToken, AuthSession, Org, OrgMember, Project,
                            User)

USER_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:Group"
ERROR_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:Error"
LIST_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
PATCH_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:PatchOp"

router = APIRouter(prefix="/scim/v2")


async def _db(request: Request):
    conn = connect(request.app.state.db_path)
    try:
        yield conn
    finally:
        await conn.close()


def _require_token(request: Request) -> None:
    expected = os.environ.get("SPICE_SCIM_TOKEN", "")
    if not expected:
        raise HTTPException(404, "SCIM is not configured")
    header = request.headers.get("Authorization", "")
    presented = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not presented or not hmac.compare_digest(presented, expected):
        raise HTTPException(401, "bad SCIM token")


def scim_error(status: int, detail: str) -> JSONResponse:
    return JSONResponse(
        {"schemas": [ERROR_SCHEMA], "detail": detail, "status": str(status)},
        status_code=status,
        media_type="application/scim+json")


def _user(item: dict) -> dict:
    return {
        "schemas": [USER_SCHEMA],
        "id": item["id"],
        "userName": item["email"],
        "name": {"formatted": item["name"] or item["email"].split("@")[0]},
        "displayName": item["name"] or item["email"].split("@")[0],
        "emails": [{"value": item["email"], "primary": True}],
        "active": not item["disabled"],
        "meta": {"resourceType": "User",
                 "created": _iso(item["created_at"]),
                 "lastModified": _iso(item["last_login_at"]
                                      or item["created_at"])},
    }


async def _group(conn, org: dict) -> dict:
    members = await orgs_store.members(conn, org["id"])
    return {
        "schemas": [GROUP_SCHEMA],
        "id": org["id"],
        "displayName": org["name"],
        "externalId": org["slug"],
        "members": [{"value": m["id"], "display": m["email"],
                     "type": "User"} for m in members],
        "meta": {"resourceType": "Group", "created": _iso(org["created_at"])},
    }


def _iso(stamp: float | None) -> str:
    if not stamp:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))


def _email_of(body: dict) -> str:
    email = str(body.get("userName") or "").strip().lower()
    if not email:
        for item in body.get("emails") or []:
            if isinstance(item, dict) and item.get("value"):
                email = str(item["value"]).strip().lower()
                break
    if "@" not in email or len(email) < 3:
        raise ValueError("userName must be an email address")
    return email


def _name_of(body: dict, email: str) -> str:
    name = body.get("displayName")
    if not name and isinstance(body.get("name"), dict):
        name = body["name"].get("formatted")
    return str(name or email.split("@")[0]).strip()[:200]


def _filter(query: str) -> tuple[str, str] | None:
    match = re.match(r'^\s*(\w+)\s+eq\s+"?([^"]*)"?\s*$', query or "")
    if match:
        return match.group(1), match.group(2)
    return None


@router.get("/Users", dependencies=[Depends(_require_token)])
async def list_users(request: Request, conn: AsyncSession = Depends(_db)):
    start = max(1, int(request.query_params.get("startIndex", 1)))
    count = max(0, min(int(request.query_params.get("count", 100)), 1000))
    stmt = select(*User.__table__.c).order_by(User.email)
    parsed = _filter(request.query_params.get("filter", ""))
    if parsed:
        key, value = parsed
        if key == "userName":
            stmt = stmt.where(func.lower(User.email) == value.lower())
        elif key == "active" and value.lower() in ("true", "false"):
            stmt = stmt.where(User.disabled == (0 if value.lower() == "true"
                                                else 1))
    found = [as_row(item) for item in await conn.execute(stmt)]
    page = found[start - 1:start - 1 + count]
    return JSONResponse({
        "schemas": [LIST_SCHEMA], "totalResults": len(found),
        "startIndex": start, "itemsPerPage": len(page),
        "Resources": [_user(item) for item in page],
    }, media_type="application/scim+json")


@router.get("/Users/{user_id}", dependencies=[Depends(_require_token)])
async def get_user(user_id: str, conn: AsyncSession = Depends(_db)):
    item = await users_store.get(conn, user_id)
    if item is None:
        return scim_error(404, "user not found")
    return JSONResponse(_user(item), media_type="application/scim+json")


@router.post("/Users", status_code=201,
             dependencies=[Depends(_require_token)])
async def create_user(request: Request, conn: AsyncSession = Depends(_db)):
    body = await _json(request)
    try:
        email = _email_of(body)
    except ValueError as exc:
        return scim_error(400, str(exc))
    if await users_store.exists(conn, email):
        return scim_error(409, "userName already exists")
    password = str(body.get("password") or secrets.token_hex(32))
    user_id = uuid.uuid4().hex
    await users_store.create(
        conn, user_id, email, _name_of(body, email), hash_password(password),
        time.time(), None, disabled=not body.get("active", True))
    await audit_store.write(conn, None, "scim.user_create", user_id,
                            {"userName": email})
    await conn.commit()
    item = await users_store.get(conn, user_id) or {}
    return JSONResponse(_user(item), status_code=201,
                        media_type="application/scim+json")


@router.put("/Users/{user_id}", dependencies=[Depends(_require_token)])
async def replace_user(user_id: str, request: Request,
                       conn: AsyncSession = Depends(_db)):
    body = await _json(request)
    item = await users_store.get(conn, user_id)
    if item is None:
        return scim_error(404, "user not found")
    try:
        email = _email_of(body)
    except ValueError as exc:
        return scim_error(400, str(exc))
    if await users_store.another_with_email(conn, email, user_id):
        return scim_error(409, "userName already exists")
    active = bool(body.get("active", True))
    await users_store.update_profile(conn, user_id, _name_of(body, email),
                                     email)
    await users_store.set_disabled(conn, user_id, not active)
    await _apply_active(conn, user_id, active)
    await audit_store.write(conn, None, "scim.user_replace", user_id,
                            {"userName": email, "active": active})
    await conn.commit()
    item = await users_store.get(conn, user_id) or {}
    return JSONResponse(_user(item), media_type="application/scim+json")


@router.patch("/Users/{user_id}", dependencies=[Depends(_require_token)])
async def patch_user(user_id: str, request: Request,
                     conn: AsyncSession = Depends(_db)):
    body = await _json(request)
    item = await users_store.get(conn, user_id)
    if item is None:
        return scim_error(404, "user not found")
    email, name, disabled = item["email"], item["name"], item["disabled"]
    password = None
    operations = body.get("Operations") or body.get("operations") or []
    if not isinstance(operations, list):
        return scim_error(400, "Operations must be a list")
    for op in operations:
        if not isinstance(op, dict):
            return scim_error(400, "each operation must be an object")
        action = str(op.get("op") or "").lower()
        path = str(op.get("path") or "").lower()
        value = op.get("value")
        if action not in ("add", "replace", "remove"):
            return scim_error(400, "op must be add, replace or remove")
        if not path and isinstance(value, dict):
            for key, entry in value.items():
                if key.lower() == "active":
                    disabled = 0 if entry else 1
                elif key.lower() == "username":
                    email = str(entry).strip().lower()
                elif key.lower() == "displayname":
                    name = str(entry).strip()[:200]
                elif key.lower() == "password":
                    password = str(entry)
            continue
        if path == "active":
            disabled = 0 if _truth(value) else 1
        elif path == "username":
            email = str(value or "").strip().lower()
        elif path in ("displayname", "name.formatted"):
            name = str(value or "").strip()[:200]
        elif path == "password":
            password = str(value or "")
        else:
            return scim_error(400, f"unsupported path {path}")
    if "@" not in email or len(email) < 3:
        return scim_error(400, "userName must be an email address")
    if await users_store.another_with_email(conn, email, user_id):
        return scim_error(409, "userName already exists")
    await users_store.update_profile(conn, user_id, name, email)
    await users_store.set_disabled(conn, user_id, bool(disabled))
    if password:
        await users_store.set_password(conn, user_id, hash_password(password))
    await _apply_active(conn, user_id, not disabled)
    await audit_store.write(conn, None, "scim.user_patch", user_id,
                            {"userName": email, "active": not disabled})
    await conn.commit()
    item = await users_store.get(conn, user_id) or {}
    return JSONResponse(_user(item), media_type="application/scim+json")


@router.delete("/Users/{user_id}", status_code=204,
               dependencies=[Depends(_require_token)])
async def delete_user(user_id: str, conn: AsyncSession = Depends(_db)):
    item = await users_store.get(conn, user_id)
    if item is None:
        return scim_error(404, "user not found")
    await users_store.set_disabled(conn, user_id, True)
    await _apply_active(conn, user_id, False)
    await audit_store.write(conn, None, "scim.user_deactivate", user_id)
    await conn.commit()
    return Response(status_code=204)


async def _apply_active(conn, user_id: str, active: bool) -> None:
    """Turning a user off cuts every way back in; turning one on changes
    nothing else."""
    if active:
        return
    await conn.execute(sql_delete(AuthSession)
                       .where(AuthSession.user_id == user_id))
    await conn.execute(sql_delete(ApiToken).where(ApiToken.user_id == user_id))


def _truth(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


@router.get("/Groups", dependencies=[Depends(_require_token)])
async def list_groups(request: Request, conn: AsyncSession = Depends(_db)):
    start = max(1, int(request.query_params.get("startIndex", 1)))
    count = max(0, min(int(request.query_params.get("count", 100)), 1000))
    stmt = select(*Org.__table__.c).order_by(Org.name)
    parsed = _filter(request.query_params.get("filter", ""))
    if parsed and parsed[0] == "displayName":
        stmt = stmt.where(func.lower(Org.name) == parsed[1].lower())
    found = [as_row(item) for item in await conn.execute(stmt)]
    page = found[start - 1:start - 1 + count]
    return JSONResponse({
        "schemas": [LIST_SCHEMA], "totalResults": len(found),
        "startIndex": start, "itemsPerPage": len(page),
        "Resources": [await _group(conn, org) for org in page],
    }, media_type="application/scim+json")


@router.get("/Groups/{group_id}", dependencies=[Depends(_require_token)])
async def get_group(group_id: str, conn: AsyncSession = Depends(_db)):
    org = await orgs_store.get(conn, group_id)
    if org is None:
        return scim_error(404, "group not found")
    return JSONResponse(await _group(conn, org),
                        media_type="application/scim+json")


@router.post("/Groups", status_code=201,
             dependencies=[Depends(_require_token)])
async def create_group(request: Request, conn: AsyncSession = Depends(_db)):
    body = await _json(request)
    name = str(body.get("displayName") or "").strip()
    if not name:
        return scim_error(400, "displayName is required")
    slug = str(body.get("externalId") or "").strip().lower()
    slug = re.sub(r"[^a-z0-9-]+", "-", slug or name.lower()).strip("-")[:60]
    if not slug:
        return scim_error(400, "displayName must contain letters or digits")
    base, suffix = slug, 2
    while (await conn.execute(
            select(Org.id).where(Org.slug == slug))).scalar_one_or_none():
        slug = f"{base}-{suffix}"
        suffix += 1
    group_id = uuid.uuid4().hex
    await orgs_store.create(conn, group_id, slug, name[:120], time.time())
    problem = await _set_members(conn, group_id, body.get("members") or [],
                                 "add")
    if problem:
        await conn.rollback()
        return scim_error(400, problem)
    await audit_store.write(conn, None, "scim.group_create", group_id,
                            {"name": name})
    await conn.commit()
    org = await orgs_store.get(conn, group_id) or {}
    return JSONResponse(await _group(conn, org), status_code=201,
                        media_type="application/scim+json")


@router.patch("/Groups/{group_id}", dependencies=[Depends(_require_token)])
async def patch_group(group_id: str, request: Request,
                      conn: AsyncSession = Depends(_db)):
    body = await _json(request)
    org = await orgs_store.get(conn, group_id)
    if org is None:
        return scim_error(404, "group not found")
    operations = body.get("Operations") or body.get("operations") or []
    if not isinstance(operations, list):
        return scim_error(400, "Operations must be a list")
    for op in operations:
        if not isinstance(op, dict):
            return scim_error(400, "each operation must be an object")
        action = str(op.get("op") or "").lower()
        path = str(op.get("path") or "").lower()
        value = op.get("value")
        if path == "displayname":
            name = str(value or "").strip()
            if not name:
                return scim_error(400, "displayName cannot be empty")
            await orgs_store.rename(conn, group_id, name[:120])
            continue
        if path.startswith("members") and action in ("add", "remove"):
            members = value if isinstance(value, list) else [value]
            problem = await _set_members(
                conn, group_id,
                [m for m in members if isinstance(m, dict)], action)
            if problem:
                return scim_error(400, problem)
            continue
        if not path and isinstance(value, dict) and "members" in value:
            problem = await _set_members(conn, group_id,
                                         value["members"] or [], "add")
            if problem:
                return scim_error(400, problem)
            continue
        return scim_error(400, f"unsupported operation on {path or 'group'}")
    await audit_store.write(conn, None, "scim.group_patch", group_id)
    await conn.commit()
    org = await orgs_store.get(conn, group_id) or {}
    return JSONResponse(await _group(conn, org),
                        media_type="application/scim+json")


@router.delete("/Groups/{group_id}", status_code=204,
               dependencies=[Depends(_require_token)])
async def delete_group(group_id: str, conn: AsyncSession = Depends(_db)):
    org = await orgs_store.get(conn, group_id)
    if org is None:
        return scim_error(404, "group not found")
    if (await conn.execute(
            select(Project.id).where(Project.org_id == group_id)
            .limit(1))).scalar_one_or_none():
        return scim_error(409, "group still owns projects")
    await conn.execute(sql_delete(OrgMember)
                       .where(OrgMember.org_id == group_id))
    await conn.execute(sql_delete(Org).where(Org.id == group_id))
    await audit_store.write(conn, None, "scim.group_delete", group_id)
    await conn.commit()
    return Response(status_code=204)


async def _set_members(conn, group_id: str, members: list,
                       action: str) -> str | None:
    for item in members:
        if not isinstance(item, dict):
            return "each member must be an object"
        user_id = str(item.get("value") or "").strip()
        if not user_id:
            return "each member needs a value"
        if await users_store.get(conn, user_id) is None:
            return f"unknown user {user_id}"
        if action == "remove":
            await conn.execute(sql_delete(OrgMember).where(
                OrgMember.org_id == group_id, OrgMember.user_id == user_id))
        else:
            await conn.execute(
                sqlite_insert(OrgMember).values(org_id=group_id,
                                                user_id=user_id,
                                                role="member")
                .on_conflict_do_nothing())
    return None


async def _json(request: Request) -> dict:
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError:
        raise HTTPException(400, "body must be JSON")
    if not isinstance(body, dict):
        raise HTTPException(400, "body must be a JSON object")
    return body