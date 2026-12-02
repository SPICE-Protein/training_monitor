# SPDX-License-Identifier: AGPL-3.0-or-later

"""The outbound mail relay used by alerts."""
from __future__ import annotations
import asyncio
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...exec.flow import notify
from .schemas import SmtpIn, SmtpTestIn
from .access import _admin, db

router = APIRouter()

# -------------------------------------------------------------- admin email
def _smtp_public(config: dict) -> dict:
    return {
        "host": config.get("host", ""),
        "port": int(config.get("port") or 587),
        "security": config.get("security", "starttls"),
        "user": config.get("user", ""),
        "sender": config.get("sender", ""),
        "configured": bool(config.get("host")),
        "has_password": bool(config.get("password")),
    }


@router.get("/admin/smtp")
async def admin_smtp(who: rbac.Principal = Depends(_admin),
                     conn: AsyncSession = Depends(db)):
    from ...store import settings as settings_store
    return _smtp_public(await settings_store.get(conn, "smtp", {}) or {})


@router.put("/admin/smtp")
async def save_smtp(body: SmtpIn, who: rbac.Principal = Depends(_admin),
                    conn: AsyncSession = Depends(db)):
    """Store the relay used by every email alert. The password stays here."""
    from ...store import settings as settings_store
    security = body.security if body.security in ("starttls", "ssl", "none") \
        else "starttls"
    if not 1 <= body.port <= 65535:
        raise HTTPException(400, "port must be between 1 and 65535")
    config = await settings_store.get(conn, "smtp", {}) or {}
    config.update({
        "host": body.host.strip(),
        "port": body.port,
        "security": security,
        "user": body.user.strip(),
        "sender": body.sender.strip(),
    })
    if body.password is not None:
        config["password"] = body.password
    await settings_store.put(conn, "smtp", config)
    await conn.commit()
    return _smtp_public(config)


@router.post("/admin/smtp/test")
async def test_smtp(body: SmtpTestIn, who: rbac.Principal = Depends(_admin),
                    conn: AsyncSession = Depends(db)):
    """Send a test message with the saved relay, before a flow depends on it."""
    from ...store import settings as settings_store
    config = await settings_store.get(conn, "smtp", {}) or {}
    if not config.get("host"):
        raise HTTPException(400, "SMTP is not configured yet")
    to = body.to.strip()
    if not to:
        raise HTTPException(400, "enter a recipient")
    try:
        await asyncio.to_thread(
            notify.send, {"type": "email", "to": to},
            "SPICE Monitor test email", {"test": True}, 8.0, config)
    except Exception as exc:  # noqa: BLE001 - report the SMTP error verbatim
        raise HTTPException(502, f"delivery failed: {exc}") from exc
    return {"ok": True, "to": to}
