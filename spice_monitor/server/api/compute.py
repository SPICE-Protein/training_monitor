# SPDX-License-Identifier: AGPL-3.0-or-later

"""Administrator-managed logins for compute providers.

The API never returns a credential. It returns the account the provider
reports, when it was last checked and why that check failed, because that is
what a person needs to decide whether a job will start.
"""
from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import rbac
from ...compute import accounts, colab, kaggle
from ...store import audit as audit_store
from ...store import settings as settings_store
from .access import _admin, db
from .schemas import (
    ComputeAccountIn, ComputeAccountPatch, ComputeLoginFinish, ComputeLoginStart)

router = APIRouter()

LOGIN_TTL = 20 * 60


def _db_path(request: Request) -> str:
    return request.app.state.db_path


async def _check(provider: str, path: str) -> tuple[bool, str, str]:
    if provider == "kaggle":
        return await asyncio.to_thread(kaggle.check, path)
    return await asyncio.to_thread(colab.check, path)


def _credential_path(db_path: str, account: dict) -> str:
    if account["provider"] == "kaggle":
        return accounts.kaggle_config_dir(db_path, account["id"])
    return accounts.colab_credentials_path(db_path, account["id"])


async def _start_login(conn, provider: str, quota_project: str = "") -> dict:
    """Mint a sign-in URL and keep its pending state in the settings table.

    A restart between opening the page and pasting the code must not lose a
    login the user just completed in the browser, so the pending state is
    stored rather than held in process memory.
    """
    pending: dict = {"created_at": time.time()}
    if provider == "kaggle":
        state, verifier, url = kaggle.start_login()
        pending["verifier"] = verifier
    else:
        quota = (quota_project or "").strip()
        if not quota:
            raise HTTPException(
                400, "enter the Google Cloud project id before signing in")
        state, verifier, redirect_uri, url = colab.start_login()
        pending.update(verifier=verifier, redirect_uri=redirect_uri,
                       quota_project=quota)
    await settings_store.put(conn, f"compute-login:{state}", pending)
    await conn.commit()
    return {"state": state, "url": url, "expires_in": LOGIN_TTL}


async def _pending_login(conn, state: str) -> dict:
    pending = await settings_store.get(conn, f"compute-login:{state}")
    if not isinstance(pending, dict):
        raise HTTPException(400, "this sign-in is unknown; start again")
    if time.time() - float(pending.get("created_at") or 0) > LOGIN_TTL:
        raise HTTPException(400, "this sign-in expired; start again")
    return pending


async def _verify(conn, db_path: str, account: dict) -> tuple[dict, dict]:
    ok, detail, username = await _check(
        account["provider"], _credential_path(db_path, account))
    await accounts.mark_check(conn, account["id"], ok, detail, username)
    account = await accounts.get(conn, account["id"])
    return account, {"ok": ok, "detail": detail}


@router.get("/admin/compute/accounts")
async def list_compute_accounts(request: Request,
                                who: rbac.Principal = Depends(_admin),
                                conn: AsyncSession = Depends(db)):
    db_path = _db_path(request)
    found = await accounts.list_accounts(conn)
    return {"accounts": [accounts.public(db_path, row) for row in found]}


@router.post("/admin/compute/accounts", status_code=201)
async def create_compute_account(body: ComputeAccountIn, request: Request,
                                 who: rbac.Principal = Depends(_admin),
                                 conn: AsyncSession = Depends(db)):
    provider = (body.provider or "").strip().lower()
    if provider not in accounts.PROVIDERS:
        raise HTTPException(400, f"unknown provider {provider!r}")
    try:
        if provider == "kaggle":
            prepared = await asyncio.to_thread(
                kaggle.prepare_text, body.credentials, body.kind or "auto")
        else:
            prepared = await asyncio.to_thread(
                colab.prepare_text, body.credentials, body.quota_project)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    db_path = _db_path(request)
    try:
        account = await accounts.create(
            conn, db_path, provider, prepared, label=body.label,
            is_default=body.is_default)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await audit_store.write(
        conn, who.user_id, "compute.account_create", account["id"],
        {"provider": provider, "label": account["label"],
         "kind": accounts.kind_of(db_path, account)})
    # Commit before the check: validation is a network call, and holding the
    # database write lock for its timeout would stall every other writer.
    await conn.commit()
    check = None
    if body.check:
        account, check = await _verify(conn, db_path, account)
        await conn.commit()
    return {"account": accounts.public(db_path, account), "check": check}


@router.patch("/admin/compute/accounts/{account_id}")
async def patch_compute_account(account_id: str, body: ComputeAccountPatch,
                                request: Request,
                                who: rbac.Principal = Depends(_admin),
                                conn: AsyncSession = Depends(db)):
    try:
        account = await accounts.update(
            conn, account_id, label=body.label, is_default=body.is_default)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if account is None:
        raise HTTPException(404, "compute account not found")
    await conn.commit()
    return {"account": accounts.public(_db_path(request), account)}


@router.delete("/admin/compute/accounts/{account_id}")
async def delete_compute_account(account_id: str, request: Request,
                                 who: rbac.Principal = Depends(_admin),
                                 conn: AsyncSession = Depends(db)):
    account = await accounts.get(conn, account_id)
    if account is None:
        raise HTTPException(404, "compute account not found")
    await accounts.remove(conn, _db_path(request), account_id)
    await audit_store.write(conn, who.user_id, "compute.account_delete",
                            account_id, {"provider": account["provider"],
                                         "label": account["label"]})
    await conn.commit()
    return {"ok": True}


@router.post("/admin/compute/accounts/{account_id}/check")
async def check_compute_account(account_id: str, request: Request,
                                who: rbac.Principal = Depends(_admin),
                                conn: AsyncSession = Depends(db)):
    account = await accounts.get(conn, account_id)
    if account is None:
        raise HTTPException(404, "compute account not found")
    account, check = await _verify(conn, _db_path(request), account)
    await conn.commit()
    return {"account": accounts.public(_db_path(request), account),
            "check": check}


# ----------------------------------------------------------- provider OAuth
@router.post("/admin/compute/{provider}/login")
async def start_compute_login(provider: str,
                              body: ComputeLoginStart | None = None,
                              who: rbac.Principal = Depends(_admin),
                              conn: AsyncSession = Depends(db)):
    provider = provider.strip().lower()
    if provider not in accounts.PROVIDERS:
        raise HTTPException(404, f"unknown provider {provider!r}")
    try:
        return await _start_login(
            conn, provider, body.quota_project if body else "")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/admin/compute/{provider}/login/{state}")
async def compute_login_status(provider: str, state: str,
                               who: rbac.Principal = Depends(_admin),
                               conn: AsyncSession = Depends(db)):
    provider = provider.strip().lower()
    if provider not in accounts.PROVIDERS:
        raise HTTPException(404, f"unknown provider {provider!r}")
    if provider != "colab":
        return {"status": "manual"}
    await _pending_login(conn, state)
    return colab.callback_status(state)


@router.post("/admin/compute/{provider}/login/{state}")
async def finish_compute_login(provider: str, state: str,
                               body: ComputeLoginFinish, request: Request,
                               who: rbac.Principal = Depends(_admin),
                               conn: AsyncSession = Depends(db)):
    provider = provider.strip().lower()
    if provider not in accounts.PROVIDERS:
        raise HTTPException(404, f"unknown provider {provider!r}")
    pending = await _pending_login(conn, state)
    try:
        if provider == "kaggle":
            prepared = await asyncio.to_thread(
                kaggle.exchange, body.code, pending.get("verifier") or "")
        else:
            pasted = (body.code or "").strip()
            if pasted:
                await asyncio.to_thread(colab.drop_login, state)
                code = pasted
            else:
                seen = colab.callback_status(state)
                if seen.get("status") == "error":
                    raise HTTPException(
                        400, seen.get("detail") or "Google refused the sign-in")
                code = await asyncio.to_thread(colab.take_code, state)
            if not code:
                raise HTTPException(
                    400, "Google has not returned to the monitor yet; finish "
                         "the sign-in in the browser or paste the code")
            quota = (body.quota_project or pending.get("quota_project")
                     or "").strip()
            prepared = await asyncio.to_thread(
                colab.exchange, code, quota, pending.get("verifier") or "",
                pending.get("redirect_uri") or "")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    db_path = _db_path(request)
    account = await accounts.create(
        conn, db_path, provider, prepared, label=body.label,
        is_default=body.is_default)
    if provider == "kaggle":
        # The token exchange already proves the login; the first real check
        # would only repeat the same call the adapter makes at job time.
        detail = "signed in with Kaggle OAuth"
        await accounts.mark_check(conn, account["id"], True, detail,
                                  prepared.username)
        account = await accounts.get(conn, account["id"])
        check = {"ok": True, "detail": detail}
    else:
        account, check = await _verify(conn, db_path, account)
    await settings_store.drop(conn, f"compute-login:{state}")
    await audit_store.write(
        conn, who.user_id, "compute.account_create", account["id"],
        {"provider": provider, "label": account["label"], "kind": "oauth"})
    await conn.commit()
    return {"account": accounts.public(db_path, account), "check": check}
