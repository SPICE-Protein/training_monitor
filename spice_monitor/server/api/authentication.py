# SPDX-License-Identifier: AGPL-3.0-or-later

"""Sign-in, OIDC, sessions and personal API tokens."""
from __future__ import annotations
import asyncio
import hmac
import secrets
import time
import uuid
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import invites, oidc, rbac, sessions
from ...auth.passwords import hash_password, verify_password
from ...store import audit as audit_store, users as users_store
from ...store.models import OidcState
from .schemas import LoginIn, ProfileIn, RegisterIn, TokenIn
from .access import db, principal

LOGIN_WINDOW = 300
LOGIN_MAX = 10
router = APIRouter()


async def _start_session(request: Request, response: Response, conn,
                         user_id: str) -> None:
    secret = await sessions.create_session(
        conn, user_id, request.headers.get("user-agent", ""),
        request.client.host if request.client else "")
    response.set_cookie(
        "spice_session", secret, httponly=True, samesite="lax", path="/",
        max_age=sessions.SESSION_TTL,
        secure=request.url.scheme == "https")

# -------------------------------------------------------------------- auth
@router.post("/auth/login")
async def login(body: LoginIn, request: Request, response: Response,
                conn: AsyncSession = Depends(db)):
    attempts = request.app.state.login_attempts
    key = body.email.lower()
    count, until = attempts.get(key, (0, 0.0))
    now = time.time()
    if until > now:
        raise HTTPException(429, "too many attempts; wait a few minutes")
    user = await users_store.find_by_email(conn, key)
    if user is not None and user["disabled"]:
        raise HTTPException(403, "this account is disabled")
    if user is None or not verify_password(body.password, user["password_hash"]):
        attempts[key] = (count + 1, now + LOGIN_WINDOW if count + 1 >= LOGIN_MAX else 0.0)
        await audit_store.write(
            conn, user["id"] if user else None, "auth.login_failed", key,
            {"ip": request.client.host if request.client else "",
             "attempts": count + 1})
        await conn.commit()
        raise HTTPException(401, "wrong email or password")
    attempts.pop(key, None)
    await users_store.set_last_login(conn, user["id"], time.time())
    await audit_store.write(conn, user["id"], "auth.login", user["email"],
                            {"ip": request.client.host
                             if request.client else ""})
    await _start_session(request, response, conn, user["id"])
    await conn.commit()
    return {"user": {"id": user["id"], "email": user["email"],
                     "name": user["name"], "is_admin": bool(user["is_admin"])}}


@router.post("/auth/register", status_code=201)
async def register(body: RegisterIn, request: Request, response: Response,
                   conn: AsyncSession = Depends(db)):
    """Create an account from an administrator's invitation code.

    Codes are single-use and may be bound to one email address. A bad code is
    rate-limited per IP so the register form cannot be used to grind codes.
    """
    attempts = request.app.state.login_attempts
    ip = request.client.host if request.client else ""
    key = f"register:{ip}"
    count, until = attempts.get(key, (0, 0.0))
    now = time.time()
    if until > now:
        raise HTTPException(429, "too many attempts; wait a few minutes")

    email = body.email.strip().lower()
    if "@" not in email or len(email) < 3:
        raise HTTPException(400, "enter a valid email")
    if len(body.password) < 8:
        raise HTTPException(400, "password must be at least 8 characters")

    code = body.code.strip()
    invite = await invites.find_invite(conn, code)
    if invite is None or invite["used_by"] or invite["revoked_at"] or (
                invite["expires_at"] and invite["expires_at"] < now):
        attempts[key] = (count + 1,
                         now + LOGIN_WINDOW if count + 1 >= LOGIN_MAX else 0.0)
        raise HTTPException(400, "invite code is not valid")
    if invite["email"] and invite["email"] != email:
        raise HTTPException(400, "this invite is for another email address")
    if await users_store.exists(conn, email):
        raise HTTPException(409, "email already registered")

    user_id = uuid.uuid4().hex
    try:
        if not await invites.claim_invite(conn, code, user_id):
            raise HTTPException(400, "invite code is not valid")
        await users_store.create(
            conn, user_id, email,
            body.name.strip()[:120] or email.split("@")[0],
            hash_password(body.password), now, now)
    except HTTPException:
        await conn.rollback()
        raise
    except IntegrityError:
        await conn.rollback()
        raise HTTPException(409, "email already registered")
    attempts.pop(key, None)
    await audit_store.write(conn, user_id, "auth.register", email)
    await _start_session(request, response, conn, user_id)
    await conn.commit()
    return {"user": {"id": user_id, "email": email,
                     "name": body.name.strip()[:120] or email.split("@")[0],
                     "is_admin": False}}


@router.post("/auth/logout")
async def logout(request: Request, response: Response,
                 conn: AsyncSession = Depends(db)):
    cookie = request.cookies.get("spice_session", "")
    if cookie:
        user = await sessions.session_user(conn, cookie)
        if user is not None:
            await audit_store.write(conn, user["id"], "auth.logout",
                                    user["email"])
        await sessions.drop_session(conn, cookie)
        await conn.commit()
    response.delete_cookie("spice_session", path="/")
    return {"ok": True}


@router.get("/auth/oidc/status")
async def oidc_status():
    cfg = oidc.config()
    return {"enabled": cfg is not None,
            "label": cfg["label"] if cfg else ""}


@router.get("/auth/oidc/start")
async def oidc_start(request: Request, response: Response,
                     conn: AsyncSession = Depends(db)):
    """Mint a single-use state and hand back the provider's authorize URL.

    The state is also written to an HttpOnly cookie. The callback requires
    both halves, so a link minted in one browser cannot finish a login in
    another, which is what stops login CSRF.
    """
    cfg = oidc.config()
    if cfg is None:
        raise HTTPException(404, "single sign-on is not configured")
    now = time.time()
    await conn.execute(delete(OidcState).where(
        OidcState.created_at < now - oidc.STATE_TTL))
    state = secrets.token_urlsafe(24)
    await conn.execute(sqlite_insert(OidcState).values(state=state,
                                                       created_at=now))
    await conn.commit()
    response.set_cookie(
        "spice_oidc_state", state, httponly=True, samesite="lax", path="/",
        max_age=oidc.STATE_TTL, secure=request.url.scheme == "https")
    try:
        return {"url": oidc.authorize_url(cfg, state)}
    except (OSError, ValueError) as exc:
        raise HTTPException(502, f"identity provider is unreachable: {exc}")


@router.get("/auth/oidc/callback")
async def oidc_callback(request: Request,
                        conn: AsyncSession = Depends(db)):
    """Finish the code exchange and issue the ordinary session cookie."""
    cfg = oidc.config()
    if cfg is None:
        raise HTTPException(404, "single sign-on is not configured")
    if request.query_params.get("error"):
        raise HTTPException(400, "identity provider refused the login")
    state = request.query_params.get("state", "")
    if not state or not hmac.compare_digest(
            request.cookies.get("spice_oidc_state", ""), state):
        raise HTTPException(400, "login state does not belong to this browser")
    created_at = (await conn.execute(
        select(OidcState.created_at).where(OidcState.state == state)
    )).scalar_one_or_none()
    if created_at is None:
        raise HTTPException(400, "unknown or already used login state")
    await conn.execute(delete(OidcState).where(OidcState.state == state))
    if created_at < time.time() - oidc.STATE_TTL:
        await conn.commit()
        raise HTTPException(400, "login took too long; start again")
    code = request.query_params.get("code", "")
    if not code:
        await conn.commit()
        raise HTTPException(400, "provider returned no code")
    try:
        identity = await asyncio.to_thread(oidc.exchange, cfg, code)
    except (OSError, ValueError) as exc:
        await conn.commit()
        raise HTTPException(400, f"single sign-on failed: {exc}")

    now = time.time()
    user = await users_store.find_by_email(conn, identity["email"])
    if user is None:
        user_id = uuid.uuid4().hex
        await users_store.create(
            conn, user_id, identity["email"], identity["name"],
            hash_password(secrets.token_hex(32)), now, now)
        await audit_store.write(conn, user_id, "auth.oidc_register",
                                identity["email"])
    else:
        user_id = user["id"]
        if user["disabled"]:
            await conn.commit()
            raise HTTPException(403, "this account is disabled")
        await users_store.set_last_login(conn, user_id, now)
    await audit_store.write(conn, user_id, "auth.oidc_login", identity["email"],
                            {"ip": request.client.host
                             if request.client else ""})
    response = RedirectResponse("/")
    response.delete_cookie("spice_oidc_state", path="/")
    await _start_session(request, response, conn, user_id)
    await conn.commit()
    return response


@router.get("/auth/me")
async def me(who: rbac.Principal = Depends(principal),
             conn: AsyncSession = Depends(db)):
    if who.user_id is None:
        return {"user": None}
    user = await users_store.summary(conn, who.user_id)
    return {"user": user,
            "token_project": who.token_project,
            "scopes": sorted(who.scopes) if who.scopes is not None else None}


@router.patch("/auth/me")
async def update_me(body: ProfileIn, request: Request, response: Response,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    """Edit your own name, email or password.

    Anyone signed in may do this, admins included. Changing the email or the
    password asks for the current password; a new password signs out every
    other device.
    """
    if who.user_id is None:
        raise HTTPException(401, "not signed in")
    if who.scopes is not None:
        raise HTTPException(403, "edit your profile from the browser")
    user = await users_store.get(conn, who.user_id)
    if user is None:
        raise HTTPException(404, "user not found")

    name = (body.name.strip()[:120] if body.name is not None
            else user["name"])
    email = (body.email or "").strip().lower() or user["email"]
    changing_email = email != user["email"]
    changing_password = bool(body.new_password)

    if body.name is not None and not name:
        raise HTTPException(400, "name cannot be empty")
    if changing_email:
        if "@" not in email or len(email) < 3:
            raise HTTPException(400, "enter a valid email")
        if await users_store.another_with_email(conn, email, who.user_id):
            raise HTTPException(409, "email already registered")
    if changing_password and len(body.new_password or "") < 8:
        raise HTTPException(400, "password must be at least 8 characters")
    if changing_email or changing_password:
        if not body.current_password or not verify_password(
                body.current_password, user["password_hash"]):
            raise HTTPException(403, "current password is wrong")

    try:
        await users_store.update_profile(conn, who.user_id, name, email)
        if changing_password:
            await users_store.set_password(
                conn, who.user_id, hash_password(body.new_password or ""))
            await sessions.drop_all_sessions(conn, who.user_id)
            await _start_session(request, response, conn, who.user_id)
        await conn.commit()
    except IntegrityError:
        await conn.rollback()
        raise HTTPException(409, "email already registered")
    return {"user": {"id": who.user_id, "email": email, "name": name,
                     "is_admin": bool(user["is_admin"]),
                     "last_login_at": user["last_login_at"]}}


@router.get("/auth/tokens")
async def list_tokens(who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    return {"tokens": await sessions.list_tokens(conn, who.user_id or "")}


@router.post("/auth/tokens", status_code=201)
async def create_token(body: TokenIn, who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    if who.user_id is None or who.token_project:
        raise HTTPException(403, "create tokens from a browser session")
    if body.project_id and not await rbac.allows(conn, who, body.project_id,
                                                 "read"):
        raise HTTPException(404, "project not found")
    token_id, plaintext = await sessions.create_token(
        conn, who.user_id, body.name, body.scopes, body.project_id,
        body.ttl_days * 86400 if body.ttl_days else None)
    await audit_store.write(conn, who.user_id, "token.create", token_id,
                            {"name": body.name, "scopes": body.scopes,
                             "project_id": body.project_id})
    await conn.commit()
    return {"id": token_id, "token": plaintext}


@router.delete("/auth/tokens/{token_id}")
async def delete_token(token_id: str, who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    if not await sessions.revoke_token(conn, who.user_id or "", token_id):
        raise HTTPException(404, "token not found")
    await audit_store.write(conn, who.user_id, "token.revoke", token_id)
    await conn.commit()
    return {"ok": True}
