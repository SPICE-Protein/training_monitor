# SPDX-License-Identifier: AGPL-3.0-or-later

"""Alert channels and their test sends."""
from __future__ import annotations
import asyncio
from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...exec.flow import notify
from .access import _admin, db

router = APIRouter()

# ------------------------------------------------------------ admin alerts
async def _save_channels(conn, channels: list[dict]) -> None:
    from ...store import settings as settings_store
    await settings_store.put(conn, "alerts", channels)
    await conn.commit()


@router.get("/admin/alerts")
async def admin_alerts(who: rbac.Principal = Depends(_admin),
                       conn: AsyncSession = Depends(db)):
    return {"channels": await notify.global_channels(conn),
            "catalog": notify.channels()}


@router.post("/admin/alerts", status_code=201)
async def add_alert_channel(body: dict = Body(...),
                            who: rbac.Principal = Depends(_admin),
                            conn: AsyncSession = Depends(db)):
    try:
        channel = notify.normalize_channel(body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    channels = await notify.global_channels(conn)
    channels.append(channel)
    await _save_channels(conn, channels)
    return {"channel": channel}


@router.put("/admin/alerts/{channel_id}")
async def edit_alert_channel(channel_id: str, body: dict = Body(...),
                             who: rbac.Principal = Depends(_admin),
                             conn: AsyncSession = Depends(db)):
    channels = await notify.global_channels(conn)
    index = next((i for i, ch in enumerate(channels)
                  if str(ch.get("id")) == channel_id), None)
    if index is None:
        raise HTTPException(404, "alert channel not found")
    try:
        channel = notify.normalize_channel(body, channel_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    channels[index] = channel
    await _save_channels(conn, channels)
    return {"channel": channel}


@router.delete("/admin/alerts/{channel_id}")
async def delete_alert_channel(channel_id: str,
                               who: rbac.Principal = Depends(_admin),
                               conn: AsyncSession = Depends(db)):
    channels = await notify.global_channels(conn)
    kept = [ch for ch in channels if str(ch.get("id")) != channel_id]
    if len(kept) == len(channels):
        raise HTTPException(404, "alert channel not found")
    await _save_channels(conn, kept)
    return {"ok": True}


@router.post("/admin/alerts/{channel_id}/test")
async def test_alert_channel(channel_id: str,
                             who: rbac.Principal = Depends(_admin),
                             conn: AsyncSession = Depends(db)):
    channel = next((ch for ch in await notify.global_channels(conn)
                    if str(ch.get("id")) == channel_id), None)
    if channel is None:
        raise HTTPException(404, "alert channel not found")
    try:
        await asyncio.to_thread(notify.send, channel,
                                "SPICE Monitor test alert", {"test": True},
                                8.0, await notify.smtp_settings(conn))
    except Exception as exc:  # noqa: BLE001 - surface the transport error
        raise HTTPException(502, f"delivery failed: {exc}") from exc
    return {"ok": True}
