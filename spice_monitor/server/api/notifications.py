# SPDX-License-Identifier: AGPL-3.0-or-later

"""Project notification history and test sends."""
from __future__ import annotations
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...exec.flow import notify
from .schemas import NotifyIn
from .access import _project, db, principal

router = APIRouter()

# ---------------------------------------------------------- notifications
@router.get("/alerts/channels")
async def alert_channels(who: rbac.Principal = Depends(principal)):
    """What the alert form renders: one entry per supported destination."""
    return {"channels": notify.channels()}


@router.get("/alerts/configured")
async def configured_alerts(who: rbac.Principal = Depends(principal),
                            conn: AsyncSession = Depends(db)):
    """Names and types only; destinations are an administrator's business."""
    return {"channels": [
        {"name": channel.get("name"), "type": channel.get("type")}
        for channel in await notify.global_channels(conn)
    ]}


@router.get("/projects/{pid}/notifications")
async def list_notifications(pid: str, limit: int = 100,
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"notifications": await notify.recent(
        conn, pid, max(1, min(500, limit)))}


@router.post("/projects/{pid}/notifications/test", status_code=201)
async def test_notification(pid: str, body: NotifyIn,
                            who: rbac.Principal = Depends(principal),
                            conn: AsyncSession = Depends(db)):
    """Fan one test alert out to every channel, and record each attempt."""
    project = await _project(conn, who, pid, "manage")
    targets = await notify.global_channels(conn)
    if not targets:
        raise HTTPException(400, "no alert channels are configured")
    text = body.text or f"[{project['slug']}] test alert"
    rows = await notify.deliver(conn, pid, "", targets, text,
                                {"project": pid, "test": True})
    if not any(row["status"] == "sent" for row in rows):
        detail = "; ".join(f"{row['target']}: {row['error']}" for row in rows)
        raise HTTPException(502, f"every channel failed: {detail[:600]}")
    return {"results": rows}
