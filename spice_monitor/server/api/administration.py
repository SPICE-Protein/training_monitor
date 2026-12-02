# SPDX-License-Identifier: AGPL-3.0-or-later

"""Audit log, invitations, users and uploaded adapters."""
from __future__ import annotations
import asyncio
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import invites, rbac
from ...store import audit as audit_store, users as users_store
from .schemas import AdapterUploadIn, InviteIn
from .access import _admin, db

router = APIRouter()

# ------------------------------------------------------------------- admin
@router.get("/admin/audit")
async def admin_audit(action: str = "", user_id: str = "", limit: int = 200,
                      before_id: int | None = None,
                      who: rbac.Principal = Depends(_admin),
                      conn: AsyncSession = Depends(db)):
    """The append-only trail. Newest first; `before_id` pages backwards."""
    return {"events": await audit_store.list_events(conn, limit, action,
                                                    user_id, before_id)}


@router.get("/admin/invites")
async def admin_invites(who: rbac.Principal = Depends(_admin),
                        conn: AsyncSession = Depends(db)):
    items = await invites.list_invites(conn)
    emails = await users_store.emails(conn)
    for item in items:
        item["created_by_email"] = emails.get(item["created_by"])
        item["used_by_email"] = (emails.get(item["used_by"])
                                 if item["used_by"] else None)
    return {"invites": items}


@router.post("/admin/invites", status_code=201)
async def admin_create_invite(body: InviteIn,
                              who: rbac.Principal = Depends(_admin),
                              conn: AsyncSession = Depends(db)):
    email = (body.email or "").strip().lower() or None
    if email and ("@" not in email or len(email) < 3):
        raise HTTPException(400, "enter a valid email")
    ttl = 7 if body.ttl_days is None else max(0, min(body.ttl_days, 365))
    invite_id, code = await invites.create_invite(
        conn, who.user_id or "", email, body.note, ttl)
    await conn.commit()
    return {"id": invite_id, "code": code}


@router.delete("/admin/invites/{invite_id}")
async def admin_revoke_invite(invite_id: str,
                              who: rbac.Principal = Depends(_admin),
                              conn: AsyncSession = Depends(db)):
    if not await invites.revoke_invite(conn, invite_id):
        raise HTTPException(404, "invite not found or already used")
    await conn.commit()
    return {"ok": True}


@router.get("/admin/users")
async def admin_users(who: rbac.Principal = Depends(_admin),
                      conn: AsyncSession = Depends(db)):
    out = []
    for user in await users_store.list_users(conn):
        user["is_admin"] = bool(user["is_admin"])
        out.append(user)
    return {"users": out}


# ----------------------------------------------------------- admin plugins
@router.get("/admin/adapters")
async def admin_adapters(who: rbac.Principal = Depends(_admin)):
    from ...adapters import plugins
    return {"directory": plugins.plugin_dir(),
            "adapters": await asyncio.to_thread(plugins.catalog)}


@router.post("/admin/adapters", status_code=201)
async def install_adapter(body: AdapterUploadIn,
                          who: rbac.Principal = Depends(_admin)):
    """Store one Python adapter file. It runs in the server process."""
    from ...adapters import plugins
    try:
        entry = await asyncio.to_thread(plugins.install, body.filename,
                                        body.source)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(500, f"could not write the adapter: {exc}") from exc
    return {"adapter": entry}


@router.delete("/admin/adapters/{name}")
async def remove_adapter(name: str, who: rbac.Principal = Depends(_admin)):
    from ...adapters import plugins
    if not await asyncio.to_thread(plugins.remove, name):
        raise HTTPException(404, "adapter not found")
    return {"ok": True}
