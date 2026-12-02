# SPDX-License-Identifier: AGPL-3.0-or-later

"""The v1 HTTP API.

Every route that touches a project goes through `_project`, which returns 404
when the principal has no access. A caller learns nothing about projects it
cannot see.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import math
import os
import secrets
import shutil
import tempfile
import time
import uuid
from typing import Any

from fastapi import (APIRouter, Body, Depends, File, Form, HTTPException,
                     Request, Response, UploadFile)
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import invites, oidc, rbac, sessions
from ..auth.passwords import hash_password, verify_password
from ..exec import placement, policy as exec_policy
from ..exec.executor import JobRunner, load_flows
from ..exec.flow import nodes as flow_nodes
from ..exec.graph import nodes as graph_nodes
from ..exec.graph.runtime import GraphRunner
from ..exec.flow import notify
from ..exec.flow.defaults import default_for
from ..exec.flow.runtime import FlowError, run_graph
from ..exec.state_store import KaggleStateStore, LocalStateStore
from ..sources import source_for
from ..sources.spice import dedup_pathb
from ..store import (artifacts as artifacts_store, audit as audit_store, blobs,
                     datasets as datasets_store, evals as evals_store,
                     files as files_store, flows as flows_store,
                     graphs as graphs_store, jobs as jobs_store,
                     layouts as layouts_store, llm as llm_store, media, metrics,
                     orgs as orgs_store, projects as projects_store,
                     reports as reports_store, runs as runs_store,
                     sweeps as sweeps_store, tasks as tasks_store,
                     users as users_store)
from ..store.db import connect, row as as_row, rows as as_rows, select_rows
from ..store.models import (Annotation, ExecJob, GraphNodeRun, GraphRun, Metric,
                            OidcState, Project, Run, RunSession, RunTable,
                            Task)
from . import panels

router = APIRouter(prefix="/api/v1")

LOGIN_WINDOW = 300
LOGIN_MAX = 10
MEDIA_MAX_BYTES = 25 * 1024 * 1024
ARTIFACT_MAX_BYTES = 64 * 1024 * 1024
FILE_MAX_BYTES = 2 * 1024 * 1024 * 1024
FILES_MAX_BYTES = 4 * 1024 * 1024 * 1024


# ---------------------------------------------------------------- plumbing
async def db(request: Request):
    conn = connect(request.app.state.db_path)
    try:
        yield conn
    finally:
        await conn.close()


async def _token_principal(conn, plaintext: str) -> rbac.Principal:
    """The principal a plaintext API token names, or 401."""
    row = await sessions.token_row(conn, plaintext)
    if row is None:
        raise HTTPException(401, "bad token")
    user = await users_store.get(conn, row["user_id"])
    if user is None or user["disabled"]:
        raise HTTPException(401, "bad token")
    return rbac.Principal(user_id=row["user_id"],
                          is_admin=bool(user["is_admin"]),
                          scopes=set(row["scopes"]),
                          token_project=row["project_id"])


async def principal(request: Request,
                    conn: AsyncSession = Depends(db)) -> rbac.Principal:
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        return await _token_principal(conn, header[7:].strip())
    cookie = request.cookies.get("spice_session", "")
    user = await sessions.session_user(conn, cookie) if cookie else None
    if user is None:
        raise HTTPException(401, "not signed in")
    return rbac.Principal(user_id=user["id"], is_admin=bool(user["is_admin"]))


def _admin(who: rbac.Principal = Depends(principal)) -> rbac.Principal:
    # An API token of an administrator is still an administrator; scopes do
    # not narrow who may issue invitations.
    if not (who.is_admin and who.user_id):
        raise HTTPException(403, "administrator access required")
    return who


async def _start_session(request: Request, response: Response, conn,
                         user_id: str) -> None:
    secret = await sessions.create_session(
        conn, user_id, request.headers.get("user-agent", ""),
        request.client.host if request.client else "")
    response.set_cookie(
        "spice_session", secret, httponly=True, samesite="lax", path="/",
        max_age=sessions.SESSION_TTL,
        secure=request.url.scheme == "https")


async def _project(conn, who: rbac.Principal, pid: str,
                   need: str = "read") -> dict:
    found = await projects_store.get(conn, pid)
    if found is None or found["archived"]:
        raise HTTPException(404, "project not found")
    if not await rbac.allows(conn, who, pid, need):
        raise HTTPException(404, "project not found")
    out = dict(found)
    try:
        out["config"] = json.loads(out["config"] or "{}")
    except ValueError:
        out["config"] = {}
    return out


async def _run(conn, who: rbac.Principal, run_id: str) -> dict:
    run = await runs_store.get(conn, run_id)
    if run is None:
        raise HTTPException(404, "run not found")
    if not await rbac.may_read_run(conn, who, run):
        raise HTTPException(404, "run not found")
    return run


# ------------------------------------------------------------------ models
class LoginIn(BaseModel):
    email: str
    password: str


class RegisterIn(BaseModel):
    code: str
    email: str
    name: str = ""
    password: str


class InviteIn(BaseModel):
    email: str | None = None
    note: str = ""
    ttl_days: int | None = 7


class ProfileIn(BaseModel):
    name: str | None = None
    email: str | None = None
    current_password: str | None = None
    new_password: str | None = None


class TokenIn(BaseModel):
    name: str = ""
    scopes: list[str] = Field(default_factory=lambda: ["read"])
    project_id: str | None = None
    ttl_days: int | None = None


class OrgIn(BaseModel):
    slug: str
    name: str


class OrgPatch(BaseModel):
    name: str | None = None


class MemberIn(BaseModel):
    email: str
    role: str = "member"


class ProjectIn(BaseModel):
    org_id: str
    slug: str
    name: str
    description: str = ""
    kind: str = "generic"
    config: dict = Field(default_factory=dict)


class JudgeIn(BaseModel):
    span_id: str = ""


class EvalSetIn(BaseModel):
    name: str
    description: str = ""
    items: list[dict] = Field(default_factory=list)


class EvalRunIn(BaseModel):
    limit: int = 50
    threshold: float | None = None


class ProjectPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    config: dict | None = None
    archived: bool | None = None


class AdapterUploadIn(BaseModel):
    filename: str
    source: str


class SshTestIn(BaseModel):
    host: str


class SmtpIn(BaseModel):
    host: str = ""
    port: int = 587
    security: str = "starttls"
    user: str = ""
    sender: str = ""
    # None keeps the saved password, "" clears it.
    password: str | None = None


class SmtpTestIn(BaseModel):
    to: str


class TaskIn(BaseModel):
    title: str
    body: str = ""
    status: str = "backlog"
    priority: int = 2
    assignee_id: str | None = None
    run_id: str | None = None


class TaskPatch(BaseModel):
    title: str | None = None
    body: str | None = None
    status: str | None = None
    priority: int | None = None
    assignee_id: str | None = None
    run_id: str | None = None
    position: float | None = None


class RunIn(BaseModel):
    key: str
    name: str | None = None
    config: dict = Field(default_factory=dict)
    state: str = "running"


class Point(BaseModel):
    key: str
    step: float
    value: float | None = None
    attempt: int | None = None
    wall: float | None = None


class MetricsIn(BaseModel):
    points: list[Point]


class HeartbeatIn(BaseModel):
    run: str
    data: dict = Field(default_factory=dict)
    state: str | None = None


class SessionBeatIn(BaseModel):
    """The per-episode heartbeat `spice_rl/train_post.py` already sends.

    A Kaggle session cannot be read until it is harvested, so the kernel
    posts one of these per episode. The field names are that payload's, not
    the dashboard's; the handler maps them onto metrics and the run summary.
    """

    tag: str
    ep: int
    max_episodes: int = 0
    q_mean: float | None = None
    q_site_mean: float | None = None
    fit_best: float | None = None
    fit_mean: float | None = None
    n_survivors: int | None = None
    steps_mean: float | None = None
    env: list[float | None] | None = None
    site_gate: bool | None = None
    ts: float | None = None


class IngestIn(BaseModel):
    run: str
    points: list[Point]


class ShareIn(BaseModel):
    email: str


class FlowIn(BaseModel):
    name: str
    doc: dict


class LayoutIn(BaseModel):
    doc: dict


class DryRunIn(BaseModel):
    ctx: dict = Field(default_factory=dict)


class JobIn(BaseModel):
    spec: dict
    flow_id: str | None = None


class PlacementIn(BaseModel):
    need: list[str] = Field(default_factory=list)
    hours: float = 0.0
    budget: float | None = None


class PolicyIn(BaseModel):
    failures: int = 0


class ActionIn(BaseModel):
    action: str


class NotifyIn(BaseModel):
    # Kept so older clients still post a body; channels are server-wide now.
    target: str = ""
    text: str = ""


class ImportIn(BaseModel):
    run: str
    path: str


class MlflowIn(BaseModel):
    path: str
    prefix: str = ""


class FileFolderIn(BaseModel):
    path: str = ""
    name: str


class FileRenameIn(BaseModel):
    path: str
    name: str


class FileSourceIn(BaseModel):
    path: str = ""
    type: str = "event-dir"


class FileImportIn(BaseModel):
    path: str
    importer: str = "tensorboard"
    run: str = ""
    prefix: str = ""


class ArtifactIn(BaseModel):
    name: str
    kind: str = "file"
    uri: str = ""
    sha256: str | None = None
    size: int | None = None
    meta: dict = Field(default_factory=dict)
    version: int | None = None
    run: str = ""
    role: str = "output"


class ArtifactLinkIn(BaseModel):
    run: str
    role: str = "output"


class ReportIn(BaseModel):
    name: str = "report"
    title: str = ""
    doc: dict = Field(default_factory=dict)


class PublishIn(BaseModel):
    expires_days: float | None = None


class DatasetIn(BaseModel):
    name: str
    description: str = ""


class DatasetVersionIn(BaseModel):
    manifest: list[dict]
    note: str = ""


class SweepIn(BaseModel):
    name: str
    method: str = "grid"
    params: dict = Field(default_factory=dict)
    budget: int | None = None
    seed: int = 0
    command: str = ""
    # A metric name, or {"metric": "val_loss", "goal": "min"}. Required by
    # the built-in bayes method, which reads it from finished trials' runs.
    objective: str | dict | None = None
    # {"patience": 5, "min_delta": 0, "target": 0.9}: cancel pending trials
    # once the best objective stalls or reaches the target.
    early_stop: dict | None = None
    # {"min_trials": 2, "min_delta": 0}: cancel a running trial whose live
    # objective trails the median of finished trials by more than min_delta.
    pruning: dict | None = None
    # {"factor": 3, "rounds": 3, "start_resource": 5, "scale": 3}: successive
    # halving; each round promotes the best third to a larger budget.
    halving: dict | None = None


class ClaimIn(BaseModel):
    worker: str = ""


class SweepTrialIn(BaseModel):
    state: str
    run: str = ""
    job: str = ""
    note: str | None = None


class SweepLaunchIn(BaseModel):
    spec: dict = Field(default_factory=dict)
    flow_id: str | None = None


class LlmIngestIn(BaseModel):
    spans: list[dict]
    run: str = ""


class LlmScoreIn(BaseModel):
    score: float
    span_id: str = ""
    comment: str = ""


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
    from ..adapters import plugins
    return {"directory": plugins.plugin_dir(),
            "adapters": await asyncio.to_thread(plugins.catalog)}


@router.post("/admin/adapters", status_code=201)
async def install_adapter(body: AdapterUploadIn,
                          who: rbac.Principal = Depends(_admin)):
    """Store one Python adapter file. It runs in the server process."""
    from ..adapters import plugins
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
    from ..adapters import plugins
    if not await asyncio.to_thread(plugins.remove, name):
        raise HTTPException(404, "adapter not found")
    return {"ok": True}


# --------------------------------------------------------------- admin ssh
@router.get("/admin/ssh")
async def admin_ssh(request: Request, who: rbac.Principal = Depends(_admin)):
    from . import ssh
    data_dir = request.app.state.data_dir
    try:
        key = await asyncio.to_thread(ssh.public_key, data_dir)
    except (OSError, RuntimeError) as exc:
        raise HTTPException(500, f"could not create the key: {exc}") from exc
    return {"public_key": key, "path": ssh.key_path(data_dir)}


@router.post("/admin/ssh/rotate")
async def rotate_ssh(request: Request,
                     who: rbac.Principal = Depends(_admin)):
    from . import ssh
    try:
        key = await asyncio.to_thread(ssh.rotate, request.app.state.data_dir)
    except (OSError, RuntimeError) as exc:
        raise HTTPException(500, f"could not rotate the key: {exc}") from exc
    return {"public_key": key}


@router.post("/admin/ssh/test")
async def test_ssh(body: SshTestIn, request: Request,
                   who: rbac.Principal = Depends(_admin)):
    """Check that the monitor key can log in, before a project relies on it."""
    from . import ssh
    return await asyncio.to_thread(ssh.check_login, body.host,
                                   request.app.state.data_dir)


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
    from ..store import settings as settings_store
    return _smtp_public(await settings_store.get(conn, "smtp", {}) or {})


@router.put("/admin/smtp")
async def save_smtp(body: SmtpIn, who: rbac.Principal = Depends(_admin),
                    conn: AsyncSession = Depends(db)):
    """Store the relay used by every email alert. The password stays here."""
    from ..store import settings as settings_store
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
    from ..store import settings as settings_store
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


# ------------------------------------------------------------ admin alerts
async def _save_channels(conn, channels: list[dict]) -> None:
    from ..store import settings as settings_store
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


# ---------------------------------------------------------------- projects
@router.get("/projects")
async def list_projects(who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    rows = await rbac.visible_projects(conn, who)
    for row in rows:
        try:
            row["config"] = json.loads(row["config"] or "{}")
        except ValueError:
            row["config"] = {}
    return {"projects": rows}


@router.get("/shared/runs")
async def list_shared_runs(who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    if not who.user_id or not who.may("read"):
        return {"runs": []}
    found = await runs_store.shared_with(conn, who.user_id)
    if who.token_project:
        # Same bound as reading the run itself: a project token cannot
        # enumerate grants that point outside its project.
        found = [row for row in found
                 if row["project_id"] == who.token_project]
    return {"runs": found}


@router.post("/projects", status_code=201)
async def create_project(body: ProjectIn,
                         who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    if not await rbac.org_allows(conn, who, body.org_id, "manage"):
        raise HTTPException(404, "org not found")
    pid = uuid.uuid4().hex
    now = time.time()
    try:
        await projects_store.create(
            conn, pid, body.org_id, body.slug.lower(), body.name,
            body.description, body.kind, body.config, who.user_id, now)
    except IntegrityError as exc:
        raise HTTPException(409, "slug already used in this org") from exc
    await flows_store.create(conn, pid, "failed",
                             default_for("session.failed"))
    harvest_id = await flows_store.create(conn, pid, "harvest",
                                          default_for("harvest.done"))
    await audit_store.write(conn, who.user_id, "project.create", pid,
                            {"slug": body.slug.lower(), "name": body.name})
    await projects_store.update(conn, pid, flow_id=harvest_id)
    await conn.commit()
    return {"id": pid, "slug": body.slug.lower(), "flow_id": harvest_id}


@router.get("/projects/{pid}")
async def get_project(pid: str, who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    return {"project": await _project(conn, who, pid)}


@router.patch("/projects/{pid}")
async def patch_project(pid: str, body: ProjectPatch,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    fields: dict = {}
    for name in ("name", "description"):
        value = getattr(body, name)
        if value is not None:
            fields[name] = value
    if body.config is not None:
        fields["config"] = body.config
    if body.archived is not None:
        fields["archived"] = int(body.archived)
    if fields:
        await projects_store.update(conn, pid, **fields)
        await audit_store.write(
            conn, who.user_id, "project.update", pid,
            {name: fields[name] for name in ("name", "description", "archived")
             if name in fields}
            | ({"config": True} if "config" in fields else {}))
        await conn.commit()
    return {"project": await _project(conn, who, pid)}


@router.delete("/projects/{pid}")
async def archive_project(pid: str, who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    await projects_store.archive(conn, pid)
    await audit_store.write(conn, who.user_id, "project.archive", pid)
    await conn.commit()
    return {"ok": True}


# ------------------------------------------------------------------- files
def _workspace(request: Request, pid: str) -> str:
    return files_store.root_for(request.app.state.db_path, pid)


def _bad_path(exc: Exception) -> HTTPException:
    return HTTPException(400, str(exc))


@router.get("/projects/{pid}/files")
async def list_project_files(pid: str, request: Request, path: str = "",
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    root = _workspace(request, pid)
    try:
        await asyncio.to_thread(os.makedirs, root, mode=0o777, exist_ok=True)
        return await asyncio.to_thread(files_store.list_dir, root, path)
    except files_store.PathError as exc:
        raise _bad_path(exc) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "folder not found") from exc
    except NotADirectoryError as exc:
        raise HTTPException(400, "that path is a file") from exc


@router.post("/projects/{pid}/files/upload", status_code=201)
async def upload_project_files(
        pid: str, request: Request,
        files: list[UploadFile] = File(...),
        paths: list[str] = Form(default=[]),
        overwrite: bool = Form(default=False),
        who: rbac.Principal = Depends(principal),
        conn: AsyncSession = Depends(db)):
    """Stream files into the workspace, keeping folder uploads structured.

    `paths[i]` is the relative destination for `files[i]`. A browser folder
    picker sends `folder/sub/file`, so one request recreates the tree. When
    the field is absent the upload's own file name is used.
    """
    await _project(conn, who, pid, "manage")
    root = _workspace(request, pid)
    saved = []
    total = 0
    for index, upload in enumerate(files):
        try:
            relative = (paths[index].strip()
                        if index < len(paths) and paths[index].strip()
                        else upload.filename or "")
            if not relative:
                raise files_store.PathError("upload has no file name")
            name, size = await asyncio.to_thread(
                files_store.save_upload, root, relative, upload.file,
                FILE_MAX_BYTES, overwrite)
        except files_store.PathError as exc:
            raise _bad_path(exc) from exc
        except FileExistsError as exc:
            raise HTTPException(
                409, f"{exc.args[0]} already exists; replace it explicitly"
            ) from exc
        except files_store.TooLarge as exc:
            raise HTTPException(
                413, f"{exc.args[0]} is larger than 2 GiB") from exc
        finally:
            await upload.close()
        saved.append(name)
        total += size
        if total > FILES_MAX_BYTES:
            raise HTTPException(413, "this upload batch is larger than 4 GiB")
    if not saved:
        raise HTTPException(400, "no files in the request")
    await audit_store.write(conn, who.user_id, "file.upload", pid,
                            {"files": saved[:50], "count": len(saved),
                             "bytes": total})
    await conn.commit()
    return {"files": saved, "count": len(saved), "bytes": total}


@router.post("/projects/{pid}/files/folder", status_code=201)
async def create_project_folder(pid: str, body: FileFolderIn,
                                request: Request,
                                who: rbac.Principal = Depends(principal),
                                conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    root = _workspace(request, pid)
    relative = files_store.join(body.path, body.name)
    try:
        entry = await asyncio.to_thread(files_store.create_dir, root, relative)
    except files_store.PathError as exc:
        raise _bad_path(exc) from exc
    except FileExistsError as exc:
        raise HTTPException(409, f"{relative} already exists") from exc
    await audit_store.write(conn, who.user_id, "file.folder", pid,
                            {"path": relative})
    await conn.commit()
    return {"entry": entry}


@router.post("/projects/{pid}/files/rename")
async def rename_project_file(pid: str, body: FileRenameIn,
                              request: Request,
                              who: rbac.Principal = Depends(principal),
                              conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    root = _workspace(request, pid)
    try:
        entry = await asyncio.to_thread(
            files_store.rename, root, body.path, body.name)
    except files_store.PathError as exc:
        raise _bad_path(exc) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "file not found") from exc
    except FileExistsError as exc:
        raise HTTPException(409, f"{exc.args[0]} already exists") from exc
    await audit_store.write(conn, who.user_id, "file.rename", pid,
                            {"from": body.path, "to": entry.get("path", "")})
    await conn.commit()
    return {"entry": entry}


@router.delete("/projects/{pid}/files")
async def delete_project_file(pid: str, path: str, request: Request,
                              who: rbac.Principal = Depends(principal),
                              conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    root = _workspace(request, pid)
    try:
        gone = await asyncio.to_thread(files_store.delete, root, path)
    except files_store.PathError as exc:
        raise _bad_path(exc) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "file not found") from exc
    await audit_store.write(conn, who.user_id, "file.delete", pid,
                            {"path": gone})
    await conn.commit()
    return {"ok": True, "path": gone}


@router.get("/projects/{pid}/files/download")
async def download_project_file(pid: str, path: str, request: Request,
                                who: rbac.Principal = Depends(principal),
                                conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    root = _workspace(request, pid)
    try:
        target = files_store.resolve(root, path)
    except files_store.PathError as exc:
        raise _bad_path(exc) from exc
    if not os.path.isfile(target):
        raise HTTPException(404, "file not found")
    return FileResponse(target, filename=os.path.basename(target))


@router.get("/projects/{pid}/files/archive")
async def archive_project_file(pid: str, request: Request, path: str = "",
                               who: rbac.Principal = Depends(principal),
                               conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    root = _workspace(request, pid)
    temp_root = os.path.join(request.app.state.data_dir, "tmp")
    await asyncio.to_thread(os.makedirs, temp_root, mode=0o777,
                            exist_ok=True)
    temp_dir = await asyncio.to_thread(tempfile.mkdtemp, prefix="archive-",
                                       dir=temp_root)
    try:
        zip_path, _, name = await asyncio.to_thread(
            files_store.archive, root, path, temp_dir)
    except files_store.PathError as exc:
        await asyncio.to_thread(shutil.rmtree, temp_dir, True)
        raise _bad_path(exc) from exc
    except FileNotFoundError as exc:
        await asyncio.to_thread(shutil.rmtree, temp_dir, True)
        raise HTTPException(404, "folder not found") from exc
    except BaseException:
        await asyncio.to_thread(shutil.rmtree, temp_dir, True)
        raise
    return FileResponse(
        zip_path, filename=name,
        background=BackgroundTask(shutil.rmtree, temp_dir, True))


@router.post("/projects/{pid}/files/source")
async def set_project_source(pid: str, body: FileSourceIn, request: Request,
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    """Point the project watcher at a workspace folder."""
    project = await _project(conn, who, pid, "manage")
    if body.type not in ("event-dir", "csv-dir", "spice-state"):
        raise HTTPException(400, "unknown source type")
    root = _workspace(request, pid)
    try:
        target = files_store.resolve(root, body.path)
    except files_store.PathError as exc:
        raise _bad_path(exc) from exc
    if not os.path.isdir(target):
        raise HTTPException(400, "choose a folder")
    config = dict(project["config"])
    source = dict(config.get("source") or {})
    source.pop("dir", None)
    source.pop("build_dir", None)
    source["type"] = body.type
    source["build_dir" if body.type == "spice-state" else "dir"] = target
    config["source"] = source
    await projects_store.update(conn, pid, config=config)
    await audit_store.write(conn, who.user_id, "project.source", pid,
                            {"type": body.type, "path": body.path})
    await conn.commit()
    return {"project": await _project(conn, who, pid)}


@router.post("/projects/{pid}/files/import", status_code=201)
async def import_project_files(pid: str, body: FileImportIn, request: Request,
                               who: rbac.Principal = Depends(principal),
                               conn: AsyncSession = Depends(db)):
    """Run one of the importers against a path inside the workspace."""
    await _project(conn, who, pid, "manage")
    root = _workspace(request, pid)
    try:
        target = files_store.resolve(root, body.path)
    except files_store.PathError as exc:
        raise _bad_path(exc) from exc
    if not os.path.exists(target):
        raise HTTPException(404, "path not found")
    importer = body.importer.strip().lower()
    try:
        if importer == "tensorboard":
            from ..sources import tensorboard_import

            if not body.run.strip():
                raise HTTPException(
                    400, "a TensorBoard import needs a run key")
            out = await tensorboard_import.import_path(
                conn, pid, body.run.strip(), target)
        elif importer in ("mlflow", "wandb", "swanlab"):
            from ..sources import mlflow_import, swanlab_import, wandb_import

            module = {"mlflow": mlflow_import, "wandb": wandb_import,
                      "swanlab": swanlab_import}[importer]
            out = await module.import_path(conn, pid, target, body.prefix)
        else:
            raise HTTPException(400, "unknown importer")
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(400, f"cannot import {body.path}: {exc}") from exc
    await audit_store.write(conn, who.user_id, "file.import", pid,
                            {"importer": importer, "path": body.path})
    await conn.commit()
    return {"importer": importer, "path": body.path, **out}


@router.get("/projects/{pid}/members")
async def project_members(pid: str, who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"members": await projects_store.members(conn, pid)}


@router.post("/projects/{pid}/members", status_code=201)
async def add_project_member(pid: str, body: MemberIn,
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    user = await users_store.find_by_email(conn, body.email)
    if user is None:
        raise HTTPException(404, "no user with that email")
    if body.role not in ("viewer", "editor"):
        raise HTTPException(400, "project role must be viewer or editor")
    await rbac.set_project_member(conn, pid, user["id"], body.role)
    await audit_store.write(conn, who.user_id, "project.member_add", pid,
                            {"user_id": user["id"], "email": body.email,
                             "role": body.role})
    await conn.commit()
    return {"ok": True}


@router.delete("/projects/{pid}/members/{user_id}")
async def remove_project_member(pid: str, user_id: str,
                                who: rbac.Principal = Depends(principal),
                                conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    await rbac.drop_project_member(conn, pid, user_id)
    await audit_store.write(conn, who.user_id, "project.member_remove", pid,
                            {"user_id": user_id})
    await conn.commit()
    return {"ok": True}


# ------------------------------------------------------------------ board
TASK_STATUSES = ("backlog", "ready", "doing", "review", "done")
TASK_GAP = 1000.0


async def _task(conn, pid: str, task_id: str) -> dict:
    task = await tasks_store.get(conn, pid, task_id)
    if task is None:
        raise HTTPException(404, "task not found")
    return task


@router.get("/projects/{pid}/tasks")
async def project_tasks(pid: str, who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"tasks": await tasks_store.list_tasks(conn, pid)}


@router.post("/projects/{pid}/tasks", status_code=201)
async def create_task(pid: str, body: TaskIn,
                      who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    title = body.title.strip()
    if not title:
        raise HTTPException(400, "a task needs a title")
    status = body.status if body.status in TASK_STATUSES else "backlog"
    if body.assignee_id and await users_store.get(conn,
                                                  body.assignee_id) is None:
        body.assignee_id = None
    if body.run_id:
        run = await runs_store.get(conn, body.run_id)
        if run is None or run["project_id"] != pid:
            body.run_id = None
    tail = await tasks_store.tail(conn, pid, status)
    now = time.time()
    task_id = await tasks_store.create(
        conn, pid, title[:300], body.body[:20000], status,
        max(1, min(3, body.priority)), body.assignee_id, body.run_id,
        tail + TASK_GAP, who.user_id)
    await conn.commit()
    return {"task": await _task(conn, pid, task_id)}


@router.patch("/projects/{pid}/tasks/{task_id}")
async def patch_task(pid: str, task_id: str, body: TaskPatch,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    current = await _task(conn, pid, task_id)
    fields: dict = {}
    if body.title is not None:
        title = body.title.strip()
        if not title:
            raise HTTPException(400, "a task needs a title")
        fields["title"] = title[:300]
    if body.body is not None:
        fields["body"] = body.body[:20000]
    if body.status is not None:
        if body.status not in TASK_STATUSES:
            raise HTTPException(400, "unknown column")
        if body.status != current["status"] and body.position is None:
            # Land at the bottom of the new column unless the caller says where.
            body.position = await tasks_store.tail(conn, pid, body.status) \
                + TASK_GAP
        fields["status"] = body.status
    if body.priority is not None:
        fields["priority"] = max(1, min(3, body.priority))
    if "assignee_id" in body.model_fields_set:
        if body.assignee_id and await users_store.get(conn,
                                                      body.assignee_id) is None:
            body.assignee_id = None
        fields["assignee_id"] = body.assignee_id
    if "run_id" in body.model_fields_set:
        if body.run_id:
            run = await runs_store.get(conn, body.run_id)
            if run is None or run["project_id"] != pid:
                body.run_id = None
        fields["run_id"] = body.run_id
    if body.position is not None:
        fields["position"] = float(body.position)
    if fields:
        await tasks_store.update(conn, pid, task_id, **fields)
        await conn.commit()
    return {"task": await _task(conn, pid, task_id)}


@router.delete("/projects/{pid}/tasks/{task_id}")
async def delete_task(pid: str, task_id: str,
                      who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    await _task(conn, pid, task_id)
    await tasks_store.delete(conn, pid, task_id)
    await conn.commit()
    return {"ok": True}


# ------------------------------------------------------------------- runs
@router.get("/projects/{pid}/runs")
async def project_runs(pid: str, who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"runs": await runs_store.list_runs(conn, pid)}


@router.post("/projects/{pid}/runs", status_code=201)
async def upsert_run(pid: str, body: RunIn,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    # A kernel's ingest token registers its own run on start-up; ingesting
    # metrics already creates the row, so refusing here would only lose the
    # config the client sends along with it.
    await _project(conn, who, pid, "write" if who.may("write") else "ingest")
    run_id = await runs_store.upsert(conn, pid, body.key,
                                     name=body.name or body.key,
                                     config=body.config, state=body.state)
    await conn.commit()
    return {"id": run_id, "key": body.key}


@router.post("/projects/{pid}/ingest/metrics", status_code=204)
async def ingest_metrics(pid: str, body: IngestIn,
                         who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    """Write points by run key, for kernels that only know the project token."""
    await _project(conn, who, pid, "ingest")
    run_id = await runs_store.upsert(conn, pid, body.run,
                                     name=body.run.upper())
    now = time.time()
    counts = await metrics.counts_for(
        conn, run_id, [(p.key, p.step) for p in body.points])
    points = []
    for p in body.points:
        attempt = p.attempt
        if attempt is None:
            attempt = counts.get((p.key, p.step), 0)
            counts[(p.key, p.step)] = attempt + 1
        points.append((p.key, p.step, attempt, p.value, p.wall or now))
    await metrics.log_points(conn, run_id, points)
    await runs_store.touch(conn, run_id)
    await conn.commit()


@router.post("/projects/{pid}/ingest/heartbeat", status_code=204)
async def ingest_heartbeat(pid: str, body: HeartbeatIn,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "ingest")
    fields = {"name": body.run.upper()}
    if body.state:
        fields["state"] = body.state
    run_id = await runs_store.upsert(conn, pid, body.run, **fields)
    await runs_store.update_summary(conn, run_id, body.data)
    await runs_store.touch(conn, run_id)
    await sweeps_store.maybe_prune_run(conn, run_id)
    await conn.commit()


@router.post("/projects/{pid}/ingest/session", status_code=204)
async def ingest_session(pid: str, body: SessionBeatIn, request: Request,
                         conn: AsyncSession = Depends(db)):
    """One episode of progress from a session that is still running.

    A Kaggle session cannot be read until it is harvested, so the training
    loop posts its own heartbeat per episode. That code predates this API and
    sends the token as `X-Auth-Token`; a Bearer token is accepted too. The
    points use the metric names the harvest writes, so the live sample is
    replaced by the full row at the same step when the session ends.
    """
    plaintext = request.headers.get("X-Auth-Token", "")
    if not plaintext:
        header = request.headers.get("Authorization", "")
        if header.lower().startswith("bearer "):
            plaintext = header[7:].strip()
    if not plaintext:
        raise HTTPException(401, "bad token")
    who = await _token_principal(conn, plaintext)
    await _project(conn, who, pid, "ingest")

    run_id = await runs_store.upsert(conn, pid, body.tag,
                                     name=body.tag.upper(), state="running",
                                     adapter="kaggle")
    now = time.time()
    values = [("b_q_mean", body.q_mean), ("site_q_mean", body.q_site_mean),
              ("fit_best", body.fit_best), ("fit_mean", body.fit_mean),
              ("n_survivors", body.n_survivors),
              ("b_steps_mean", body.steps_mean)]
    env = {}
    if body.env and len(body.env) == 3:
        env = {"ph": body.env[0], "temp": body.env[1],
               "ionic": body.env[2]}
        values += [("env_ph", body.env[0]), ("env_temp", body.env[1]),
                   ("env_ionic", body.env[2])]
    points = [(key, float(body.ep), 0, value, body.ts or now)
              for key, value in values if value is not None]
    await metrics.log_points(conn, run_id, points)

    run = await runs_store.get(conn, run_id) or {}
    summary = run.get("summary") or {}
    patch = {"status": "running",
             "episodes": max(int(summary.get("episodes") or 0), body.ep + 1),
             "last_q": body.q_mean, "last_fit": body.fit_best,
             "last_survivors": body.n_survivors}
    if body.max_episodes:
        patch["max_episodes"] = body.max_episodes
    if env:
        patch["last_env"] = env
    best = summary.get("best_q")
    if body.q_mean is not None and (best is None or body.q_mean > best):
        patch["best_q"] = body.q_mean
    await runs_store.update_summary(conn, run_id, patch)
    await runs_store.touch(conn, run_id)
    await conn.commit()


@router.post("/projects/{pid}/ingest/media", status_code=201)
async def ingest_media(pid: str, request: Request, run: str, key: str = "figure",
                       step: float = 0.0,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    """Upload one image or file as the raw request body.

    Raw bytes rather than multipart keep the client stdlib-only and the form
    parser out of the dependency list. The media type comes from the request
    header, so a caller that does not set one gets a download link instead of
    a broken `<img>`.
    """
    await _project(conn, who, pid, "ingest")
    data = await request.body()
    if not data:
        raise HTTPException(400, "empty body")
    if len(data) > MEDIA_MAX_BYTES:
        raise HTTPException(413, f"media is limited to {MEDIA_MAX_BYTES} bytes")
    mime = (request.headers.get("content-type") or "application/octet-stream")
    mime = mime.split(";")[0].strip().lower() or "application/octet-stream"
    run_id = await runs_store.upsert(conn, pid, run, name=run.upper())
    root = blobs.root_for(request.app.state.db_path)
    sha = await asyncio.to_thread(blobs.put, root, data)
    media_id = await media.log(conn, run_id, key, float(step), mime, sha,
                               len(data))
    await runs_store.touch(conn, run_id)
    await conn.commit()
    return {"id": media_id, "key": key, "step": float(step), "sha256": sha,
            "size": len(data), "mime": mime}


@router.post("/runs/{run_id}/metrics", status_code=204)
async def run_metrics(run_id: str, body: MetricsIn,
                      who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    run = await _run(conn, who, run_id)
    if not await rbac.allows(conn, who, run["project_id"], "write"):
        raise HTTPException(404, "run not found")
    now = time.time()
    counts = await metrics.counts_for(
        conn, run_id, [(p.key, p.step) for p in body.points])
    points = []
    for p in body.points:
        attempt = p.attempt
        if attempt is None:
            attempt = counts.get((p.key, p.step), 0)
            counts[(p.key, p.step)] = attempt + 1
        points.append((p.key, p.step, attempt, p.value, p.wall or now))
    await metrics.log_points(conn, run_id, points)
    await runs_store.touch(conn, run_id)
    await conn.commit()


@router.get("/runs/{run_id}")
async def get_run(run_id: str, who: rbac.Principal = Depends(principal),
                  conn: AsyncSession = Depends(db)):
    run = await _run(conn, who, run_id)
    return {"run": run, "keys": await metrics.keys(conn, run_id)}


@router.get("/runs/{run_id}/metrics")
async def run_series(run_id: str, keys: str = "", max_points: int = 1500,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    await _run(conn, who, run_id)
    wanted = [k.strip() for k in keys.split(",") if k.strip()]
    if not wanted:
        wanted = (await metrics.keys(conn, run_id))[:metrics.MAX_KEYS]
    return {"run_id": run_id,
            "series": await metrics.series_map(
                conn, run_id, wanted,
                max(3, min(max_points, metrics.MAX_POINTS)))}


@router.get("/projects/{pid}/series")
async def project_series(pid: str, runs: str = "", keys: str = "",
                         max_points: int = 800,
                         who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    """Series for several runs at once, which is what the compare view reads.

    Runs are named by id. A run from another project is dropped rather than
    refused, so a shared link that loses access shows less, not an error.
    Without `runs`, the 20 most recently updated runs are used.
    """
    await _project(conn, who, pid)
    wanted_ids = [item.strip() for item in runs.split(",") if item.strip()]
    if wanted_ids:
        found = as_rows(await conn.execute(
            select_rows(Run).where(Run.project_id == pid,
                                   Run.id.in_(wanted_ids))))
        order = {run_id: index for index, run_id in enumerate(wanted_ids)}
        rows = sorted(found, key=lambda row: order.get(row["id"], len(order)))
    else:
        rows = as_rows(await conn.execute(
            select_rows(Run).where(Run.project_id == pid)
            .order_by(Run.updated_at.desc()).limit(20)))
    wanted_keys = [key.strip() for key in keys.split(",") if key.strip()]
    out = []
    for row in rows:
        run = await runs_store.get(conn, row["id"]) or {}
        available = wanted_keys or (await metrics.keys(conn, row["id"]))[:8]
        out.append({
            "id": row["id"], "key": row["key"], "name": row["name"],
            "color": row["color"], "state": row["state"],
            "tags": run.get("tags") or [],
            "summary": run.get("summary") or {},
            "series": await metrics.series_map(
                conn, row["id"], available, max(50, min(max_points, 4000))),
        })
    return {"runs": out}


@router.get("/runs/{run_id}/tables")
async def run_tables(run_id: str, who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    """Which tables a run has, so a panel with no kind can pick the first."""
    await _run(conn, who, run_id)
    found = await conn.execute(
        select(RunTable.kind, RunTable.nrows, RunTable.updated_at)
        .where(RunTable.run_id == run_id).order_by(RunTable.kind))
    return {"tables": as_rows(found)}


@router.get("/runs/{run_id}/tables/{kind}")
async def run_table(run_id: str, kind: str,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    await _run(conn, who, run_id)
    row = as_row(await conn.execute(
        select(RunTable.header, RunTable.rows).where(RunTable.run_id == run_id,
                                                      RunTable.kind == kind)))
    if row is None:
        return {"header": [], "rows": []}
    header, rows = json.loads(row["header"]), json.loads(row["rows"])
    if kind.startswith("pathb"):
        # Same rule as the run summary: one row per (episode, mutation), so
        # the table cannot show more candidates than the card counts.
        rows = dedup_pathb(header, rows)
    return {"header": header, "rows": rows}


@router.get("/runs/{run_id}/media")
async def run_media(run_id: str, key: str = "", limit: int = 50,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    await _run(conn, who, run_id)
    limit = max(1, min(200, limit))
    return {"media": await media.latest(conn, run_id, key or None, limit),
            "keys": await media.keys(conn, run_id)}


@router.get("/media/{media_id}")
async def get_media(media_id: str, request: Request,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    row = await media.get(conn, media_id)
    if row is None:
        raise HTTPException(404, "media not found")
    await _run(conn, who, row["run_id"])
    root = blobs.root_for(request.app.state.db_path)
    data = await asyncio.to_thread(blobs.read, root, row["sha256"])
    if data is None:
        raise HTTPException(404, "media bytes are missing")
    return Response(content=data, media_type=row["mime"], headers={
        "Cache-Control": "private, max-age=86400",
        "Content-Disposition": "inline"})


@router.get("/runs/{run_id}/annotations")
async def run_annotations(run_id: str, who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _run(conn, who, run_id)
    found = await conn.execute(select_rows(Annotation)
                               .where(Annotation.run_id == run_id)
                               .order_by(Annotation.created_at))
    return {"annotations": as_rows(found)}


async def _shareable_run(conn, who: rbac.Principal, run_id: str) -> dict:
    run = await _run(conn, who, run_id)
    if not await rbac.allows(conn, who, run["project_id"], "write"):
        raise HTTPException(404, "run not found")
    return run


@router.get("/runs/{run_id}/shares")
async def get_run_shares(run_id: str, who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    await _shareable_run(conn, who, run_id)
    return {"shares": await rbac.run_shares(conn, run_id)}


@router.post("/runs/{run_id}/shares", status_code=201)
async def add_run_share(run_id: str, body: ShareIn,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    run = await _shareable_run(conn, who, run_id)
    email = body.email.strip().lower()
    if not email:
        raise HTTPException(400, "an email address is required")
    target = await users_store.find_by_email(conn, email)
    if target is None:
        raise HTTPException(404, "user not found")
    if target["id"] == who.user_id:
        raise HTTPException(400, "you already have access")
    if target["is_admin"] or await rbac.project_role(
            conn, target["id"], run["project_id"]):
        raise HTTPException(400, "user already has access through the project")
    if await rbac.run_granted(conn, target["id"], run_id):
        raise HTTPException(400, "this run is already shared with that user")
    await rbac.share_run(conn, run_id, target["id"], who.user_id)
    await audit_store.write(conn, who.user_id, "run.share", run_id,
                            {"email": email})
    await conn.commit()
    return {"user_id": target["id"], "email": target["email"]}


@router.delete("/runs/{run_id}/shares/{user_id}", status_code=204)
async def remove_run_share(run_id: str, user_id: str,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    await _shareable_run(conn, who, run_id)
    await rbac.unshare_run(conn, run_id, user_id)
    await audit_store.write(conn, who.user_id, "run.unshare", run_id,
                            {"user_id": user_id})
    await conn.commit()


@router.post("/runs/{run_id}/heartbeat", status_code=204)
async def heartbeat(run_id: str, body: dict = Body(default_factory=dict),
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    run = await _run(conn, who, run_id)
    if not await rbac.allows(conn, who, run["project_id"], "write"):
        raise HTTPException(404, "run not found")
    await runs_store.update_summary(conn, run_id, body)
    await runs_store.touch(conn, run_id)
    await sweeps_store.maybe_prune_run(conn, run_id)
    await conn.commit()


@router.get("/projects/{pid}/logs")
async def project_logs(pid: str, name: str = "train", tag: str = "",
                       lines: int = 200,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid)
    source = source_for(pid, project["config"])
    if source is None:
        raise HTTPException(404, "project has no watched directory")
    return {"text": await asyncio.to_thread(source.log_tail, name, tag, lines)}


# ----------------------------------------------------------------- import
@router.post("/projects/{pid}/import/tensorboard", status_code=201)
async def import_tensorboard(pid: str, body: ImportIn,
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    """Read event files from a path on the server and store their scalars.

    The path is on the host, so this needs manage rights: a project guest can
    read the dashboard and never the filesystem.
    """
    from ..sources import tensorboard_import

    await _project(conn, who, pid, "manage")
    try:
        return await tensorboard_import.import_path(conn, pid, body.run,
                                                    body.path)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(400, f"cannot import {body.path}: {exc}") from exc


async def _import_source(conn, who, pid: str, body: MlflowIn,
                         module) -> dict:
    await _project(conn, who, pid, "manage")
    try:
        return await module.import_path(conn, pid, body.path, body.prefix)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(400, f"cannot import {body.path}: {exc}") from exc


@router.post("/projects/{pid}/import/mlflow", status_code=201)
async def import_mlflow(pid: str, body: MlflowIn,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    """Import an MLflow JSON dump or a file-store directory from the host."""
    from ..sources import mlflow_import

    return await _import_source(conn, who, pid, body, mlflow_import)


@router.post("/projects/{pid}/import/wandb", status_code=201)
async def import_wandb(pid: str, body: MlflowIn,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    from ..sources import wandb_import

    return await _import_source(conn, who, pid, body, wandb_import)


@router.post("/projects/{pid}/import/swanlab", status_code=201)
async def import_swanlab(pid: str, body: MlflowIn,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    from ..sources import swanlab_import

    return await _import_source(conn, who, pid, body, swanlab_import)


# --------------------------------------------------------------------- llm
@router.post("/projects/{pid}/llm/spans", status_code=201)
async def ingest_llm_spans(pid: str, body: LlmIngestIn,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "ingest")
    run_id = (await _run_by_name(conn, pid, body.run))["id"] if body.run else None
    try:
        count = await llm_store.ingest(conn, pid, body.spans, run_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await conn.commit()
    return {"spans": count}


@router.get("/projects/{pid}/llm/traces")
async def llm_traces(pid: str, limit: int = 100,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"traces": await llm_store.traces(conn, pid, limit)}


@router.get("/projects/{pid}/llm/traces/{trace_id}")
async def llm_trace(pid: str, trace_id: str,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    item = await llm_store.trace(conn, pid, trace_id)
    if item is None:
        raise HTTPException(404, "trace not found")
    return item


@router.post("/projects/{pid}/llm/traces/{trace_id}/scores", status_code=201)
async def llm_score(pid: str, trace_id: str, body: LlmScoreIn,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    try:
        item = await llm_store.score(conn, pid, trace_id, body.score,
                                     body.span_id, body.comment, who.user_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    await conn.commit()
    return item


@router.post("/projects/{pid}/llm/traces/{trace_id}/judge", status_code=201)
async def llm_judge(pid: str, trace_id: str, body: JudgeIn | None = None,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    """Score a trace with the project's own judge command.

    The command is configured once on the project, so no model credential
    lives in the monitor and a CI job can use a deterministic stand-in.
    """
    from ..exec import judge

    project = await _project(conn, who, pid, "write")
    config = project.get("config") or {}
    spec = config.get("judge") or {}
    command = str(spec.get("command") or "").strip()
    if not command:
        raise HTTPException(
            400, "project has no judge command; set config.judge.command")
    detail = await llm_store.trace(conn, pid, trace_id)
    if detail is None:
        raise HTTPException(404, "trace not found")
    spans = detail["spans"]
    span_id = (body.span_id if body else "") or ""
    if span_id:
        spans = [span for span in spans if span["span_id"] == span_id]
        if not spans:
            raise HTTPException(404, "span not found in this trace")
    timeout = max(1.0, min(float(spec.get("timeout_s") or 60), 600.0))
    payload = {"rubric": str(spec.get("rubric") or ""),
               "trace_id": trace_id, "spans": spans}
    try:
        verdicts = await asyncio.to_thread(judge.run, command, payload, timeout)
    except judge.JudgeError as exc:
        raise HTTPException(400, str(exc)) from exc
    saved = []
    for verdict in verdicts:
        target = span_id or verdict["span_id"]
        try:
            saved.append(await llm_store.score(
                conn, pid, trace_id, verdict["score"], target,
                verdict["comment"], who.user_id))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    await conn.commit()
    return {"scores": saved}


# ------------------------------------------------------------ eval sets
async def _eval_set(conn, who: rbac.Principal, set_id: str,
                    need: str = "read") -> dict:
    item = await evals_store.get_set(conn, set_id)
    if item is None:
        raise HTTPException(404, "eval set not found")
    await _project(conn, who, item["project_id"], need)
    return item


@router.post("/projects/{pid}/llm/eval-sets", status_code=201)
async def create_eval_set(pid: str, body: EvalSetIn,
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    """Create a named set. Items are fixed at creation; runs snapshot them."""
    await _project(conn, who, pid, "write")
    try:
        item = await evals_store.create_set(conn, pid, body.name, body.items,
                                            body.description)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await conn.commit()
    return item


@router.get("/projects/{pid}/llm/eval-sets")
async def list_eval_sets(pid: str, who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"sets": await evals_store.list_sets(conn, pid)}


@router.get("/llm/eval-sets/{set_id}")
async def get_eval_set(set_id: str, who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    return await _eval_set(conn, who, set_id)


@router.delete("/llm/eval-sets/{set_id}", status_code=204)
async def delete_eval_set(set_id: str,
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    item = await _eval_set(conn, who, set_id, "manage")
    await evals_store.delete_set(conn, item["id"])
    await conn.commit()


@router.post("/llm/eval-sets/{set_id}/runs", status_code=201)
async def run_eval_set(set_id: str, body: EvalRunIn,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    """Score up to `limit` items with the project's eval command.

    The command is `config.eval.command`; it receives `{rubric, set, item}`
    on stdin. Items are judged one at a time and each result is committed
    with the run, so a long set leaves a partial run rather than nothing.
    """
    from ..exec import evalrun

    item = await _eval_set(conn, who, set_id, "write")
    project = await _project(conn, who, item["project_id"], "write")
    spec = (project.get("config") or {}).get("eval") or {}
    command = str(spec.get("command") or "").strip()
    if not command:
        raise HTTPException(
            400, "project has no eval command; set config.eval.command")
    rubric = str(spec.get("rubric") or "")
    try:
        timeout = max(1.0, min(float(spec.get("timeout_s") or 60), 600.0))
        threshold = None if body.threshold is None else float(body.threshold)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, f"bad eval config: {exc}") from exc
    if threshold is not None and not math.isfinite(threshold):
        raise HTTPException(400, "threshold must be a finite number")
    limit = max(1, min(int(body.limit or 50), evals_store.MAX_ITEMS_PER_RUN))
    entries = await evals_store.items_for(conn, set_id, limit)
    run = await evals_store.start_run(conn, item["project_id"], set_id,
                                      threshold)
    await conn.commit()
    deadline = time.monotonic() + min(600.0, max(60.0, timeout * len(entries)))
    error, failures = "", 0
    try:
        for entry in entries:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                error = "time budget exhausted before every item was scored"
                break
            payload = {"rubric": rubric, "set": item["name"],
                       "item": {"index": entry["index_no"],
                                "input": entry["input"],
                                "expected": entry["expected"],
                                "meta": entry["meta"]}}
            try:
                verdict = await asyncio.to_thread(
                    evalrun.judge, command, payload, min(timeout, remaining))
            except evalrun.JudgeError as exc:
                failures += 1
                await evals_store.save_result(
                    conn, run["id"], entry, "", None,
                    f"error: {exc}", threshold)
                await conn.commit()
                if failures >= 3:
                    error = f"stopped after {failures} failed items: {exc}"
                    break
                continue
            failures = 0
            await evals_store.save_result(
                conn, run["id"], entry, verdict["output"], verdict["score"],
                verdict["comment"], threshold)
            await conn.commit()
    finally:
        done = await evals_store.finish_run(
            conn, run["id"], error=error,
            state="failed" if error else "complete")
        await conn.commit()
    return done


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


# ------------------------------------------------------------------ panels
@router.get("/panels")
async def panel_catalog(who: rbac.Principal = Depends(principal)):
    return {"panels": panels.catalog()}


@router.get("/panels/presets")
async def panel_presets(who: rbac.Principal = Depends(principal)):
    """The dashboard presets a new project can start from."""
    return {"presets": panels.presets()}


@router.get("/exec/adapters")
async def exec_adapters(who: rbac.Principal = Depends(principal)):
    """Every execution adapter and the fields its config needs."""
    from ..adapters import registry
    return {"adapters": registry.schema()}


@router.get("/projects/{pid}/layouts")
async def list_layouts(pid: str, who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"layouts": await layouts_store.list_layouts(conn, pid)}


@router.get("/projects/{pid}/layouts/{name}")
async def get_layout(pid: str, name: str,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid)
    row = await layouts_store.get(conn, pid, name)
    if row is None:
        if name != "default":
            raise HTTPException(404, "layout not found")
        return {"doc": panels.default_layout(project["kind"])}
    return row


@router.put("/projects/{pid}/layouts/{name}")
async def put_layout(pid: str, name: str, body: LayoutIn,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    await layouts_store.put(conn, pid, name, body.doc)
    await conn.commit()
    return {"ok": True}


# ------------------------------------------------------------------- flows
@router.get("/flows/nodes")
async def flow_catalog(who: rbac.Principal = Depends(principal)):
    return {"nodes": flow_nodes.catalog(), "triggers": flow_nodes.TRIGGERS,
            "actions": flow_nodes.ACTIONS}


async def _flow(conn, who, pid: str, flow_id: str) -> dict:
    await _project(conn, who, pid)
    flow = await flows_store.get(conn, pid, flow_id)
    if flow is None:
        raise HTTPException(404, "flow not found")
    return flow


@router.get("/projects/{pid}/flows")
async def list_flows(pid: str, who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"flows": await flows_store.list_flows(conn, pid)}


@router.post("/projects/{pid}/flows", status_code=201)
async def create_flow(pid: str, body: FlowIn,
                      who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    problems = flow_nodes.validate(body.doc)
    if problems:
        raise HTTPException(400, "; ".join(problems))
    flow_id = await flows_store.create(conn, pid, body.name, body.doc)
    await conn.commit()
    return {"id": flow_id}


@router.get("/projects/{pid}/flows/{flow_id}")
async def get_flow(pid: str, flow_id: str,
                   who: rbac.Principal = Depends(principal),
                   conn: AsyncSession = Depends(db)):
    flow = await _flow(conn, who, pid, flow_id)
    return {"flow": flow, "problems": flow_nodes.validate(flow["doc"])}


@router.put("/projects/{pid}/flows/{flow_id}")
async def put_flow(pid: str, flow_id: str, body: FlowIn,
                   who: rbac.Principal = Depends(principal),
                   conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    await _flow(conn, who, pid, flow_id)
    problems = flow_nodes.validate(body.doc)
    if problems:
        raise HTTPException(400, "; ".join(problems))
    await flows_store.update(conn, flow_id, body.name, body.doc)
    await conn.commit()
    return {"ok": True}


@router.delete("/projects/{pid}/flows/{flow_id}")
async def delete_flow(pid: str, flow_id: str,
                      who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    await flows_store.delete(conn, pid, flow_id)
    await conn.commit()
    return {"ok": True}


@router.post("/projects/{pid}/flows/{flow_id}/dry-run")
async def dry_run(pid: str, flow_id: str, body: DryRunIn,
                  who: rbac.Principal = Depends(principal),
                  conn: AsyncSession = Depends(db)):
    flow = await _flow(conn, who, pid, flow_id)
    ctx = dict(body.ctx)
    trigger = next((n.get("data", {}).get("event")
                    for n in flow["doc"].get("nodes", [])
                    if n.get("type") == "trigger"), "")
    ctx.setdefault("event", trigger)
    try:
        return {"decision": run_graph(flow["doc"], ctx)}
    except FlowError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/projects/{pid}/flow-runs")
async def list_flow_runs(pid: str, who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"runs": await flows_store.list_runs(conn, pid)}


async def _flow_run(conn, who: rbac.Principal, run_id: str) -> dict:
    run = await flows_store.get_run(conn, run_id)
    if run is None:
        raise HTTPException(404, "flow run not found")
    await _project(conn, who, run["project_id"])
    return run


@router.get("/flow-runs/{run_id}")
async def get_flow_run(run_id: str, who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    return await _flow_run(conn, who, run_id)


@router.post("/flow-runs/{run_id}/replay")
async def replay_flow_run(run_id: str, who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    """Run the recorded context through the current document and compare.

    The trace is the record of what the executor decided; replaying it shows
    whether a later edit to the flow would decide the same thing.
    """
    run = await _flow_run(conn, who, run_id)
    doc = await flows_store.doc(conn, run["flow_id"])
    if doc is None:
        raise HTTPException(404, "flow not found")
    try:
        replayed = run_graph(doc, dict(run["ctx"]))
    except (ValueError, FlowError) as exc:
        raise HTTPException(400, str(exc)) from exc
    match = json.dumps(replayed, sort_keys=True) == json.dumps(
        run["result"], sort_keys=True)
    return {"match": match, "recorded": run["result"], "replay": replayed,
            "trace": replayed.get("trace", [])}


# ------------------------------------------------------------------ graphs
class GraphIn(BaseModel):
    name: str = "Run graph"
    doc: dict = Field(default_factory=lambda: {"nodes": [], "edges": []})


class GraphRunIn(BaseModel):
    ctx: dict = Field(default_factory=dict)
    trigger: str = "manual"


async def _graph(conn, who, pid: str, graph_id: str) -> dict:
    await _project(conn, who, pid)
    graph = await graphs_store.get(conn, graph_id)
    if graph is None or graph["project_id"] != pid:
        raise HTTPException(404, "graph not found")
    return graph


def _track_task(app, key: str, runner) -> None:
    """Run a job or graph in the app's loop, and forget it when it ends.

    The dictionaries are what shutdown cancels; dropping an entry on
    completion keeps them from growing with the history of the process.
    """
    graph = isinstance(runner, GraphRunner)
    runners = app.state.graph_runners if graph else app.state.runners
    tasks = app.state.graph_tasks if graph else app.state.runner_tasks
    runners[key] = runner
    task = asyncio.create_task(runner.run(),
                               name=f"{'graph' if graph else 'job'}-{key}")
    tasks[key] = task

    def _done(_task):
        tasks.pop(key, None)
        runners.pop(key, None)

    task.add_done_callback(_done)


async def _start_graph(request: Request, graph_run_id: str) -> None:
    runner = GraphRunner(request.app.state.db_path, graph_run_id,
                         poll_seconds=int(request.app.state.poll_seconds),
                         logger=lambda message: None)
    _track_task(request.app, graph_run_id, runner)


@router.get("/graphs/nodes")
async def graph_catalog(who: rbac.Principal = Depends(principal)):
    return {"nodes": graph_nodes.catalog()}


@router.get("/projects/{pid}/graphs")
async def list_graphs(pid: str, who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"graphs": [{key: value for key, value in graph.items()
                        if key != "doc"}
                       for graph in await graphs_store.list_graphs(conn, pid)]}


@router.post("/projects/{pid}/graphs", status_code=201)
async def create_graph(pid: str, body: GraphIn,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    problems = graph_nodes.validate(body.doc)
    if problems:
        raise HTTPException(400, "; ".join(problems))
    graph_id = await graphs_store.create(conn, pid, body.name, body.doc,
                                         getattr(who, "user_id", None))
    return {"id": graph_id}


@router.get("/projects/{pid}/graphs/{graph_id}")
async def get_graph(pid: str, graph_id: str,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    graph = await _graph(conn, who, pid, graph_id)
    return {"graph": graph, "problems": graph_nodes.validate(graph["doc"])}


@router.put("/projects/{pid}/graphs/{graph_id}")
async def put_graph(pid: str, graph_id: str, body: GraphIn,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    await _graph(conn, who, pid, graph_id)
    problems = graph_nodes.validate(body.doc)
    if problems:
        raise HTTPException(400, "; ".join(problems))
    await graphs_store.update(conn, graph_id, body.name, body.doc)
    return {"ok": True}


@router.delete("/projects/{pid}/graphs/{graph_id}")
async def delete_graph(pid: str, graph_id: str,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    await _graph(conn, who, pid, graph_id)
    await graphs_store.delete(conn, graph_id)
    return {"ok": True}


@router.post("/projects/{pid}/graphs/{graph_id}/run", status_code=201)
async def run_graph_now(pid: str, graph_id: str, body: GraphRunIn,
                        request: Request,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "exec")
    graph = await _graph(conn, who, pid, graph_id)
    problems = graph_nodes.validate(graph["doc"])
    if problems:
        raise HTTPException(400, "; ".join(problems))
    # One running execution per graph: two would drive the same adapter and
    # state directory at once.
    busy = (await conn.execute(
        select(GraphRun.id).where(GraphRun.graph_id == graph_id,
                                  GraphRun.status == "running")
    )).scalar_one_or_none()
    if busy:
        raise HTTPException(409, f"graph is already running as {busy}")
    run_id = await graphs_store.create_run(conn, graph, body.trigger, body.ctx)
    await conn.commit()
    try:
        await _start_graph(request, run_id)
    except Exception as exc:  # noqa: BLE001
        await conn.execute(sql_update(GraphRun)
                           .where(GraphRun.id == run_id)
                           .values(status="failed", error=str(exc)[:2000],
                                   ended_at=time.time()))
        await conn.commit()
        raise HTTPException(400, f"cannot start graph: {exc}") from exc
    return {"id": run_id}


@router.get("/projects/{pid}/graph-runs")
async def list_graph_runs(pid: str, who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"runs": await graphs_store.list_runs(conn, pid)}


@router.get("/graph-runs/{run_id}")
async def get_graph_run(run_id: str, who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    run = await graphs_store.get_run(conn, run_id)
    if run is None:
        raise HTTPException(404, "graph run not found")
    await _project(conn, who, run["project_id"])
    return {"run": run}


@router.post("/graph-runs/{run_id}/actions")
async def graph_run_action(run_id: str, body: ActionIn, request: Request,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    run = await graphs_store.get_run(conn, run_id)
    if run is None:
        raise HTTPException(404, "graph run not found")
    project = await _project(conn, who, run["project_id"], "exec")
    if body.action == "cancel":
        await graphs_store.cancel(conn, run_id)
        # Stop the session the graph is blocked on, if any. The graph runner
        # then sees the canceled status at its next check.
        job_ids = (await conn.execute(
            select(GraphNodeRun.job_id).where(
                GraphNodeRun.graph_run_id == run_id,
                GraphNodeRun.state == "running",
                GraphNodeRun.job_id.is_not(None)))).scalars().all()
        if job_ids:
            try:
                from ..adapters import registry
                adapter = registry.build(
                    project["config"].get("adapter", "none"),
                    project["config"].get("exec") or {})
                await asyncio.to_thread(adapter.cancel)
            except Exception:  # noqa: BLE001 - the status change still counts
                pass
            await conn.execute(
                sql_update(ExecJob)
                .where(ExecJob.id.in_(job_ids), ExecJob.state == "running")
                .values(state="canceled", updated_at=time.time()))
            await conn.commit()
        return {"ok": True}
    if body.action != "resume":
        raise HTTPException(400, "only cancel and resume are supported")
    if run["status"] not in ("failed", "canceled"):
        raise HTTPException(409, f"graph run is {run['status']}, not resumable")
    await conn.execute(sql_update(GraphRun).where(GraphRun.id == run_id)
                       .values(status="running", ended_at=None, error=""))
    await conn.commit()
    await _start_graph(request, run_id)
    return {"ok": True}


# ----------------------------------------------------------------- placement
@router.get("/projects/{pid}/placements")
async def project_placements(pid: str, hours: float = 0.0,
                             budget: float | None = None,
                             need: str = "",
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    """Every configured execution backend, ranked for one session."""
    project = await _project(conn, who, pid)
    wanted = {part.strip() for part in need.split(",") if part.strip()}
    rows = placement.ranked(project["config"], wanted, hours, budget)
    chosen = next((row for row in rows if row["eligible"]), None)
    return {"candidates": rows, "chosen": chosen}


@router.post("/projects/{pid}/placements/choose")
async def choose_placement(pid: str, body: PlacementIn,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid, "exec")
    chosen = placement.choose(project["config"], set(body.need), body.hours,
                              body.budget)
    if chosen is None:
        raise HTTPException(
            409, "no configured backend can take this session within its limits")
    return {"chosen": chosen,
            "candidates": placement.ranked(project["config"], set(body.need),
                                           body.hours, body.budget)}


@router.get("/projects/{pid}/policy")
async def project_policy(pid: str, who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid)
    loaded = exec_policy.load(project["config"])
    return {"policy": loaded.__dict__,
            "state": await exec_policy.state(conn, pid, loaded)}


@router.post("/projects/{pid}/policy/admit")
async def policy_admit(pid: str, body: PolicyIn,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid, "exec")
    loaded = exec_policy.load(project["config"])
    allowed, reason, retry = await exec_policy.admit(conn, pid, loaded)
    backoff = exec_policy.backoff_seconds(body.failures, loaded)
    return {"allowed": allowed, "reason": reason,
            "retry_after_seconds": retry, "backoff_seconds": backoff,
            "state": await exec_policy.state(conn, pid, loaded)}


# -------------------------------------------------------------------- exec
@router.get("/projects/{pid}/exec/jobs")
async def list_jobs(pid: str, who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"jobs": await jobs_store.list_jobs(conn, pid)}


@router.post("/projects/{pid}/exec/jobs", status_code=201)
async def create_job(pid: str, body: JobIn, request: Request,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid, "exec")
    try:
        job_id = await start_job(request.app, conn, project, body.spec,
                                 body.flow_id)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"cannot start job: {exc}") from exc
    return {"id": job_id}


@router.get("/exec/jobs/{job_id}")
async def get_job(job_id: str, who: rbac.Principal = Depends(principal),
                  conn: AsyncSession = Depends(db)):
    item = await jobs_store.get(conn, job_id)
    if item is None:
        raise HTTPException(404, "job not found")
    await _project(conn, who, item["project_id"])
    found = await conn.execute(
        select_rows(RunSession)
        .where(RunSession.run_id.in_(
            select(Run.id).where(Run.project_id == item["project_id"])))
        .order_by(RunSession.started_at.desc()).limit(200))
    return {"job": item, "sessions": as_rows(found)}


@router.post("/exec/jobs/{job_id}/actions")
async def job_action(job_id: str, body: ActionIn, request: Request,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    row = await jobs_store.get(conn, job_id)
    if row is None:
        raise HTTPException(404, "job not found")
    project = await _project(conn, who, row["project_id"], "exec")
    if body.action != "cancel":
        raise HTTPException(400, "only cancel is supported")
    config = project["config"]
    try:
        from ..adapters import registry
        adapter = registry.build(config.get("adapter", "none"),
                                 config.get("exec") or {})
        await asyncio.to_thread(adapter.cancel)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"cancel failed: {exc}") from exc
    await jobs_store.cancel(conn, job_id)
    await conn.commit()
    return {"ok": True}


# --------------------------------------------------------------- artifacts
async def _artifact(conn, who: rbac.Principal, artifact_id: str,
                    need: str = "read") -> dict:
    item = await artifacts_store.get(conn, artifact_id)
    if item is None:
        raise HTTPException(404, "artifact not found")
    await _project(conn, who, item["project_id"], need)
    return item


async def _visible_project_ids(conn, who: rbac.Principal) -> set[str]:
    return {item["id"] for item in await rbac.visible_projects(conn, who)}


def _visible_link(row: dict, visible: set[str]) -> bool:
    """A link is visible only when its run's project is readable."""
    project = row.get("run_project_id")
    return not project or project in visible


async def _artifact_links(conn, who: rbac.Principal,
                          artifact_id: str) -> list[dict]:
    """Links on an artifact, minus runs in projects this principal cannot read."""
    visible = await _visible_project_ids(conn, who)
    return [row for row in await artifacts_store.links(conn, artifact_id)
            if _visible_link(row, visible)]


@router.get("/projects/{pid}/artifacts")
async def project_artifacts(pid: str, name: str = "", kind: str = "",
                            limit: int = 300,
                            who: rbac.Principal = Depends(principal),
                            conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    items = await artifacts_store.list_artifacts(conn, pid, name, kind, limit)
    visible = await _visible_project_ids(conn, who)
    for item in items:
        item["links"] = [row for row in item.get("links") or []
                        if _visible_link(row, visible)]
    return {"artifacts": items}


@router.post("/projects/{pid}/artifacts", status_code=201)
async def register_artifact(pid: str, body: ArtifactIn,
                            who: rbac.Principal = Depends(principal),
                            conn: AsyncSession = Depends(db)):
    """Register a version. A kernel with an ingest token may call this."""
    await _project(conn, who, pid, "ingest")
    run_id = ""
    if body.run:
        run = await _run_by_name(conn, pid, body.run)
        run_id = run["id"]
    try:
        item = await artifacts_store.register(
            conn, pid, body.name, kind=body.kind, uri=body.uri,
            sha256=body.sha256, size=body.size, meta=body.meta,
            version=body.version, run_id=run_id or None, role=body.role,
            created_by=who.user_id)
    except IntegrityError as exc:
        raise HTTPException(409, "that name and version already exists") from exc
    await conn.commit()
    item["links"] = await artifacts_store.links(conn, item["id"])
    return item


@router.post("/projects/{pid}/artifacts/upload", status_code=201)
async def upload_artifact(pid: str, request: Request, name: str,
                          kind: str = "file", run: str = "", role: str = "output",
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    """Store the raw request body as a blob and register it as a version.

    Raw bytes keep the client stdlib-only, matching the media endpoint.
    """
    await _project(conn, who, pid, "ingest")
    data = await request.body()
    if not data:
        raise HTTPException(400, "empty body")
    if len(data) > ARTIFACT_MAX_BYTES:
        raise HTTPException(413, f"artifact is limited to {ARTIFACT_MAX_BYTES} bytes")
    run_id = ""
    if run:
        run_id = (await _run_by_name(conn, pid, run))["id"]
    root = blobs.root_for(request.app.state.db_path)
    sha = await asyncio.to_thread(blobs.put, root, data)
    mime = (request.headers.get("content-type") or "application/octet-stream")
    mime = mime.split(";")[0].strip().lower() or "application/octet-stream"
    item = await artifacts_store.register(
        conn, pid, name, kind=kind, uri=f"blob://{sha}", sha256=sha,
        size=len(data), meta={"mime": mime}, run_id=run_id or None, role=role,
        created_by=who.user_id)
    await conn.commit()
    item["links"] = await artifacts_store.links(conn, item["id"])
    return item


@router.get("/projects/{pid}/artifacts/{aid}")
async def get_artifact(pid: str, aid: str,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    item = await _artifact(conn, who, aid)
    if item["project_id"] != pid:
        raise HTTPException(404, "artifact not found")
    item["links"] = await _artifact_links(conn, who, aid)
    return item


@router.get("/projects/{pid}/artifacts/{aid}/lineage")
async def artifact_lineage(pid: str, aid: str, depth: int = 3,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    item = await _artifact(conn, who, aid)
    if item["project_id"] != pid:
        raise HTTPException(404, "artifact not found")
    graph = await artifacts_store.lineage(conn, aid, depth=max(1, min(depth, 6)))
    visible = await _visible_project_ids(conn, who)
    kept = {node["id"] for node in graph["nodes"]
            if not node.get("project_id") or node["project_id"] in visible}
    graph["nodes"] = [node for node in graph["nodes"] if node["id"] in kept]
    graph["edges"] = [edge for edge in graph["edges"]
                      if edge["from"] in kept and edge["to"] in kept]
    return graph


@router.delete("/projects/{pid}/artifacts/{aid}", status_code=204)
async def delete_artifact(pid: str, aid: str,
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    item = await _artifact(conn, who, aid, "write")
    if item["project_id"] != pid:
        raise HTTPException(404, "artifact not found")
    await artifacts_store.delete(conn, aid)
    await conn.commit()


@router.post("/projects/{pid}/artifacts/{aid}/links", status_code=201)
async def link_artifact(pid: str, aid: str, body: ArtifactLinkIn,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    """Link a version to a run in `pid`.

    The artifact may live in another project: using it as an input needs
    read access there, claiming it as an output needs write access, and the
    caller always needs write access to the run's own project.
    """
    await _project(conn, who, pid, "write")
    item = await artifacts_store.get(conn, aid)
    if item is None:
        raise HTTPException(404, "artifact not found")
    role = body.role if body.role in artifacts_store.ROLES else "output"
    if item["project_id"] != pid:
        await _project(conn, who, item["project_id"],
                       "write" if role == "output" else "read")
    run = await _run_by_name(conn, pid, body.run)
    await artifacts_store.link(conn, aid, run["id"], role)
    await conn.commit()
    return {"ok": True}


@router.delete("/projects/{pid}/artifacts/{aid}/links", status_code=204)
async def unlink_artifact(pid: str, aid: str, run: str, role: str = "output",
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    item = await artifacts_store.get(conn, aid)
    if item is None:
        raise HTTPException(404, "artifact not found")
    if item["project_id"] != pid:
        await _project(conn, who, item["project_id"], "read")
    found = await _run_by_name(conn, pid, run)
    await artifacts_store.unlink(conn, aid, found["id"], role)
    await conn.commit()


@router.put("/projects/{pid}/artifacts/{aid}/aliases/{alias}")
async def set_artifact_alias(pid: str, aid: str, alias: str,
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    """Point a moving label such as `best` or `prod` at this version."""
    await _project(conn, who, pid, "write")
    item = await artifacts_store.get(conn, aid)
    if item is None or item["project_id"] != pid:
        raise HTTPException(404, "artifact not found")
    try:
        item = await artifacts_store.set_alias(conn, pid, aid, alias)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await conn.commit()
    item["links"] = await _artifact_links(conn, who, aid)
    return item


@router.delete("/projects/{pid}/artifacts/{aid}/aliases/{alias}",
               status_code=204)
async def remove_artifact_alias(pid: str, aid: str, alias: str,
                                who: rbac.Principal = Depends(principal),
                                conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    item = await artifacts_store.get(conn, aid)
    if item is None or item["project_id"] != pid:
        raise HTTPException(404, "artifact not found")
    await artifacts_store.remove_alias(conn, pid, aid, alias)
    await conn.commit()


@router.get("/projects/{pid}/aliases/{name}/{alias}")
async def resolve_artifact_alias(pid: str, name: str, alias: str,
                                 who: rbac.Principal = Depends(principal),
                                 conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    item = await artifacts_store.resolve_alias(conn, pid, name, alias)
    if item is None:
        raise HTTPException(404, "no artifact carries that alias")
    item["links"] = await _artifact_links(conn, who, item["id"])
    return item


@router.get("/runs/{run_id}/artifacts")
async def run_artifacts(run_id: str, who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    run = await _run(conn, who, run_id)
    data = await artifacts_store.for_run(conn, run_id)
    visible = await _visible_project_ids(conn, who)
    for bucket in ("inputs", "outputs"):
        data[bucket] = [item for item in data[bucket]
                        if not item.get("project_id")
                        or item["project_id"] in visible]
    return {"run": {"id": run["id"], "key": run["key"],
                    "project_id": run["project_id"]}, **data}


# ----------------------------------------------------------------- reports
async def _store_report(conn, project: dict, report: dict) -> dict:
    """Freeze the panels' data into the document."""
    doc = dict(report.get("doc") or {})
    doc["data"] = await reports_store.snapshot(
        conn, project["id"], list(doc.get("runs") or []),
        list(doc.get("panels") or []))
    doc["published_at"] = time.time()
    return doc


@router.get("/projects/{pid}/reports")
async def project_reports(pid: str, who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"reports": await reports_store.list_reports(conn, pid)}


@router.post("/projects/{pid}/reports", status_code=201)
async def create_report(pid: str, body: ReportIn,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    report = await reports_store.create(conn, pid, body.name, body.doc,
                                        title=body.title,
                                        created_by=who.user_id)
    await conn.commit()
    return report


@router.get("/projects/{pid}/reports/{rid}")
async def get_report(pid: str, rid: str,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    report = await reports_store.get(conn, rid)
    if report is None or report["project_id"] != pid:
        raise HTTPException(404, "report not found")
    return report


@router.put("/projects/{pid}/reports/{rid}")
async def update_report(pid: str, rid: str, body: ReportIn,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    existing = await reports_store.get(conn, rid)
    if existing is None or existing["project_id"] != pid:
        raise HTTPException(404, "report not found")
    report = await reports_store.update(conn, rid, name=body.name,
                                        title=body.title, doc=body.doc)
    await conn.commit()
    return report


@router.delete("/projects/{pid}/reports/{rid}", status_code=204)
async def delete_report(pid: str, rid: str,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    existing = await reports_store.get(conn, rid)
    if existing is None or existing["project_id"] != pid:
        raise HTTPException(404, "report not found")
    await reports_store.delete(conn, rid)
    await conn.commit()


@router.get("/projects/{pid}/reports/{rid}/preview")
async def preview_report(pid: str, rid: str,
                         who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    project = await _project(conn, who, pid)
    report = await reports_store.get(conn, rid)
    if report is None or report["project_id"] != pid:
        raise HTTPException(404, "report not found")
    return {"doc": await _store_report(conn, project, report)}


@router.get("/projects/{pid}/reports/{rid}/export")
async def export_report(pid: str, rid: str, request: Request,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    """One self-contained HTML file: frozen numbers, inline SVG, inline images.

    Printing the file to PDF is the PDF export; the page carries no script
    and no link back to this server.
    """
    from . import report_export

    project = await _project(conn, who, pid)
    report = await reports_store.get(conn, rid)
    if report is None or report["project_id"] != pid:
        raise HTTPException(404, "report not found")
    doc = await _store_report(conn, project, report)
    root = blobs.root_for(request.app.state.db_path)
    page = await asyncio.to_thread(report_export.render, report, project, doc,
                                   root)
    name = (report.get("name") or "report").replace('"', "")
    return HTMLResponse(page, headers={
        "Content-Disposition": f'attachment; filename="{name}.html"'})


@router.post("/projects/{pid}/reports/{rid}/publish")
async def publish_report(pid: str, rid: str, body: PublishIn,
                         who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    """Freeze the current numbers and hand out a link.

    The token is returned once; the row keeps only its hash, so a lost link
    is replaced by publishing again.
    """
    project = await _project(conn, who, pid, "write")
    report = await reports_store.get(conn, rid)
    if report is None or report["project_id"] != pid:
        raise HTTPException(404, "report not found")
    doc = await _store_report(conn, project, report)
    await reports_store.update(conn, rid, doc=doc)
    token = await reports_store.publish(conn, rid, body.expires_days)
    await conn.commit()
    fresh = await reports_store.get(conn, rid) or {}
    return {"token": token, "path": f"/r/{token}",
            "expires_at": fresh.get("share_expires_at")}


@router.post("/projects/{pid}/reports/{rid}/unpublish", status_code=204)
async def unpublish_report(pid: str, rid: str,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    report = await reports_store.get(conn, rid)
    if report is None or report["project_id"] != pid:
        raise HTTPException(404, "report not found")
    await reports_store.unpublish(conn, rid)
    await conn.commit()


@router.get("/public/reports/{token}")
async def public_report(token: str, conn: AsyncSession = Depends(db)):
    """The only anonymous read: a published report, by its bearer link.

    Nothing from the project is fetched here. A share page shows the
    snapshot taken at publish time, so revoking it is one row update.
    """
    report = await reports_store.by_token(conn, token)
    if report is None:
        raise HTTPException(404, "report not found")
    project = as_row(await conn.execute(
        select(Project.name, Project.slug)
        .where(Project.id == report["project_id"])))
    return {"report": report,
            "project": {"name": project["name"], "slug": project["slug"]}
            if project else {"name": "", "slug": ""}}


@router.get("/public/reports/{token}/export")
async def public_report_export(token: str, request: Request,
                               conn: AsyncSession = Depends(db)):
    """The share page's own file: the frozen snapshot, no login, no script."""
    from . import report_export

    report = await reports_store.by_token(conn, token)
    if report is None:
        raise HTTPException(404, "report not found")
    project = as_row(await conn.execute(
        select(Project.name, Project.slug)
        .where(Project.id == report["project_id"])))
    doc = report.get("doc") or {}
    page = await asyncio.to_thread(report_export.render, report,
                                   dict(project) if project else {}, doc,
                                   blobs.root_for(request.app.state.db_path))
    name = (report.get("name") or "report").replace('"', "")
    return HTMLResponse(page, headers={
        "Content-Disposition": f'attachment; filename="{name}.html"'})


@router.get("/public/reports/{token}/media/{media_id}")
async def public_report_media(token: str, media_id: str, request: Request,
                              conn: AsyncSession = Depends(db)):
    """Bytes for a figure a published report shows.

    The lookup is bounded by the snapshot: only media attached to a run the
    report froze can be read through this link, so it cannot become a general
    media door.
    """
    report = await reports_store.by_token(conn, token)
    if report is None:
        raise HTTPException(404, "report not found")
    row = await media.get(conn, media_id)
    if row is None:
        raise HTTPException(404, "media not found")
    run_ids = {run.get("id") for run in
               ((report.get("doc") or {}).get("data") or {}).get("runs") or []}
    if row["run_id"] not in run_ids:
        raise HTTPException(404, "media not found")
    root = blobs.root_for(request.app.state.db_path)
    data = await asyncio.to_thread(blobs.read, root, row["sha256"])
    if data is None:
        raise HTTPException(404, "media bytes are missing")
    return Response(content=data, media_type=row["mime"], headers={
        "Cache-Control": "public, max-age=3600",
        "Content-Disposition": "inline"})


# ---------------------------------------------------------------- datasets
@router.get("/projects/{pid}/datasets")
async def project_datasets(pid: str, who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"datasets": await datasets_store.list_datasets(conn, pid)}


@router.post("/projects/{pid}/datasets", status_code=201)
async def create_dataset(pid: str, body: DatasetIn,
                         who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    if not body.name.strip():
        raise HTTPException(400, "dataset name is empty")
    item = await datasets_store.create(conn, pid, body.name, body.description,
                                       created_by=who.user_id)
    await conn.commit()
    return item


@router.get("/projects/{pid}/datasets/{did}")
async def get_dataset(pid: str, did: str,
                      who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    item = await datasets_store.get(conn, did)
    if item is None or item["project_id"] != pid:
        raise HTTPException(404, "dataset not found")
    return item


@router.delete("/projects/{pid}/datasets/{did}", status_code=204)
async def delete_dataset(pid: str, did: str,
                         who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    item = await datasets_store.get(conn, did)
    if item is None or item["project_id"] != pid:
        raise HTTPException(404, "dataset not found")
    await datasets_store.delete(conn, did)
    await conn.commit()


@router.post("/projects/{pid}/datasets/{did}/versions", status_code=201)
async def add_dataset_version(pid: str, did: str, body: DatasetVersionIn,
                              response: Response,
                              who: rbac.Principal = Depends(principal),
                              conn: AsyncSession = Depends(db)):
    """Register a manifest. Identical contents return the existing version.

    A training kernel may call this with its ingest token, which is how the
    data a run consumed gets recorded without a second credential.
    """
    await _project(conn, who, pid, "ingest")
    item = await datasets_store.get(conn, did)
    if item is None or item["project_id"] != pid:
        raise HTTPException(404, "dataset not found")
    try:
        version, created = await datasets_store.add_version(
            conn, did, body.manifest, body.note)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await conn.commit()
    if not created:
        response.status_code = 200
    return {"version": version, "created": created}


@router.get("/projects/{pid}/datasets/{did}/versions/{version}")
async def get_dataset_version(pid: str, did: str, version: str,
                              who: rbac.Principal = Depends(principal),
                              conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    item = await datasets_store.get(conn, did)
    if item is None or item["project_id"] != pid:
        raise HTTPException(404, "dataset not found")
    found = await datasets_store.get_version(conn, did, version)
    if found is None:
        raise HTTPException(404, "version not found")
    return found


@router.get("/projects/{pid}/datasets/{did}/diff")
async def dataset_diff(pid: str, did: str, old: str, new: str,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    item = await datasets_store.get(conn, did)
    if item is None or item["project_id"] != pid:
        raise HTTPException(404, "dataset not found")
    left = await datasets_store.get_version(conn, did, old)
    right = await datasets_store.get_version(conn, did, new)
    if left is None or right is None:
        raise HTTPException(404, "version not found")
    return datasets_store.diff(left, right)


async def _run_by_name(conn, pid: str, ref: str) -> dict:
    """Accept a run id or a run key inside the project."""
    run = (await runs_store.get(conn, ref)) if ref else None
    if run is None or run["project_id"] != pid:
        run = await runs_store.by_key(conn, pid, ref)
    if run is None or run["project_id"] != pid:
        raise HTTPException(404, "run not found")
    return run


async def start_job(app, conn, project: dict, spec: dict,
                    flow_id: str | None = None) -> str:
    """Create a job row and start its runner.

    The HTTP route and the refill scheduler both call this, so an automatic
    job and a person's job go through the same placement, adapters and flows.
    """
    job_id = await jobs_store.create(conn, project["id"], spec, flow_id)
    await conn.commit()
    try:
        await _start_runner(app, conn, project, job_id)
    except Exception as exc:
        await jobs_store.set_state(conn, job_id, "failed", str(exc))
        await conn.commit()
        raise
    return job_id


async def _start_runner(app, conn, project: dict, job_id: str) -> None:
    from ..adapters import registry

    config = dict(project["config"])
    exec_cfg = config.get("exec") or {}
    spec = await jobs_store.spec(conn, job_id)
    declared = bool(config.get("placements"))
    chosen = placement.resolve(
        config, {"push", "status", "output"},
        float(spec.get("max_hours") or exec_cfg.get("max_hours") or 0),
        spec.get("budget"))
    if chosen is None and declared:
        raise RuntimeError("no placement can take this session")
    if chosen is not None:
        exec_cfg = chosen.get("exec") or {}
        config["adapter"] = chosen["adapter"]
        config["exec"] = exec_cfg
        spec["placement"] = chosen.get("label") or chosen["adapter"]
        await jobs_store.save_spec(conn, job_id, spec)
        await conn.commit()
    adapter = registry.build(config.get("adapter", "none"), exec_cfg)
    build = (config.get("source") or {}).get("build_dir") or ""
    state_dir = os.path.join(build, "state") if build else ""
    if adapter.name == "kaggle":
        store = KaggleStateStore(
            adapter, state_dir,
            os.path.join(build, "state_pkg") if build else "")
    else:
        store = LocalStateStore(state_dir)
    flows = await load_flows(conn, project["id"])
    runner = JobRunner(app.state.db_path, project["id"], job_id, adapter,
                       store, config, flows,
                       poll_s=int(app.state.poll_seconds),
                       project_label=project["slug"])
    _track_task(app, job_id, runner)


# ------------------------------------------------------------------- sweeps
async def _sweep(conn, who: rbac.Principal, sweep_id: str,
                 need: str = "read") -> dict:
    item = await sweeps_store.get(conn, sweep_id)
    if item is None:
        raise HTTPException(404, "sweep not found")
    await _project(conn, who, item["project_id"], need)
    return item


@router.get("/projects/{pid}/sweeps")
async def project_sweeps(pid: str, who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"sweeps": await sweeps_store.list_sweeps(conn, pid)}


@router.post("/projects/{pid}/sweeps", status_code=201)
async def create_sweep(pid: str, body: SweepIn,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "exec")
    spec = {"method": body.method, "params": body.params, "seed": body.seed,
            "command": body.command}
    if body.budget is not None:
        spec["budget"] = body.budget
    if body.objective is not None:
        spec["objective"] = body.objective
    if body.early_stop is not None:
        spec["early_stop"] = body.early_stop
    if body.pruning is not None:
        spec["pruning"] = body.pruning
    if body.halving is not None:
        spec["halving"] = body.halving
    try:
        item = await sweeps_store.create(conn, pid, body.name, spec,
                                         who.user_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await conn.commit()
    return item


@router.get("/sweeps/{sweep_id}")
async def get_sweep(sweep_id: str, who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    return await _sweep(conn, who, sweep_id)


@router.delete("/sweeps/{sweep_id}")
async def delete_sweep(sweep_id: str,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    await _sweep(conn, who, sweep_id, "manage")
    await sweeps_store.delete(conn, sweep_id)
    await conn.commit()
    return {"ok": True}


@router.post("/sweeps/{sweep_id}/next", status_code=201)
async def next_sweep_trial(sweep_id: str,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    """Grow a bayes sweep by one trial, chosen from its finished results."""
    await _sweep(conn, who, sweep_id, "exec")
    try:
        trial = await sweeps_store.next_point(conn, sweep_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if trial is None:
        raise HTTPException(409, "no untried point left in this sweep")
    await conn.commit()
    return {"trial": trial}


@router.post("/sweeps/{sweep_id}/claim")
async def claim_sweep_trial(sweep_id: str, body: ClaimIn | None = None,
                            who: rbac.Principal = Depends(principal),
                            conn: AsyncSession = Depends(db)):
    await _sweep(conn, who, sweep_id, "exec")
    trial = await sweeps_store.claim(
        conn, sweep_id,
        (body.worker if body else "") or str(who.user_id or ""))
    await conn.commit()
    return {"trial": trial}


@router.post("/sweeps/{sweep_id}/trials/{trial_id}/launch", status_code=201)
async def launch_sweep_trial(sweep_id: str, trial_id: str,
                             body: SweepLaunchIn, request: Request,
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    """Create an exec job from a trial; the runner mirrors its state back."""
    item = await _sweep(conn, who, sweep_id, "exec")
    trial = next((row for row in item["trials"] if row["id"] == trial_id), None)
    if trial is None:
        raise HTTPException(404, "trial not found")
    if trial["state"] in sweeps_store.TERMINAL or trial["state"] == "running":
        raise HTTPException(409, f"trial is {trial['state']}")
    spec = dict(body.spec)
    spec["params"] = trial["params"]
    if trial.get("resource"):
        # A halving trial runs at its rung's budget, not the caller's default.
        spec["max_episodes"] = int(trial["resource"])
    spec["sweep"] = {"sweep_id": sweep_id, "trial_id": trial_id,
                     "index": trial["index_no"]}
    job_id = await jobs_store.create(conn, item["project_id"], spec,
                                     body.flow_id or "")
    await sweeps_store.set_trial(conn, sweep_id, trial_id, "claimed",
                                 job_id=job_id)
    await conn.commit()
    project = await _project(conn, who, item["project_id"], "exec")
    try:
        await _start_runner(request.app, conn, project, job_id)
    except Exception as exc:  # noqa: BLE001 - record why the launch failed
        await sweeps_store.set_trial(conn, sweep_id, trial_id, "failed",
                                     job_id=job_id, note=str(exc)[:2000])
        await jobs_store.set_state(conn, job_id, "failed", str(exc))
        await conn.commit()
        raise HTTPException(400, f"cannot start job: {exc}") from exc
    sweep = await sweeps_store.get(conn, sweep_id) or {"trials": []}
    return {"job": job_id,
            "trial": next(row for row in sweep["trials"]
                          if row["id"] == trial_id)}


@router.post("/sweeps/{sweep_id}/trials/{trial_id}")
async def update_sweep_trial(sweep_id: str, trial_id: str,
                             body: SweepTrialIn,
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    item = await _sweep(conn, who, sweep_id, "exec")
    run_id = (await _run_by_name(conn, item["project_id"], body.run))["id"] \
        if body.run else None
    try:
        trial = await sweeps_store.set_trial(
            conn, sweep_id, trial_id, body.state, run_id=run_id,
            job_id=body.job or None, note=body.note)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if trial is None:
        raise HTTPException(404, "trial not found")
    await conn.commit()
    return {"trial": trial}
