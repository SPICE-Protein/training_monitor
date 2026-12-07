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
from .schemas import ComputeAccountIn, ComputeAccountPatch, ComputeLoginFinish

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
    return accounts.colab_state_path(db_path, account["id"])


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
                colab.prepare_text, body.credentials)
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


# ------------------------------------------------------------ Kaggle OAuth
@router.post("/admin/compute/kaggle/login")
async def start_kaggle_login(who: rbac.Principal = Depends(_admin),
                             conn: AsyncSession = Depends(db)):
    """Mint an authorization URL and keep its PKCE verifier for the callback.

    The state lives in the settings table rather than in process memory: a
    restart between opening the page and pasting the code must not lose a
    login the user just completed in the browser.
    """
    state, verifier, url = kaggle.start_login()
    await settings_store.put(conn, f"compute-login:{state}", {
        "verifier": verifier, "created_at": time.time()})
    await conn.commit()
    return {"state": state, "url": url, "expires_in": LOGIN_TTL}


@router.post("/admin/compute/kaggle/login/{state}")
async def finish_kaggle_login(state: str, body: ComputeLoginFinish,
                              request: Request,
                              who: rbac.Principal = Depends(_admin),
                              conn: AsyncSession = Depends(db)):
    key = f"compute-login:{state}"
    pending = await settings_store.get(conn, key)
    if not isinstance(pending, dict):
        raise HTTPException(400, "this sign-in is unknown; start again")
    age = time.time() - float(pending.get("created_at") or 0)
    if age > LOGIN_TTL:
        await settings_store.drop(conn, key)
        await conn.commit()
        raise HTTPException(400, "this sign-in expired; start again")
    try:
        prepared = await asyncio.to_thread(
            kaggle.exchange, body.code, pending.get("verifier") or "")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    db_path = _db_path(request)
    account = await accounts.create(
        conn, db_path, "kaggle", prepared, label=body.label,
        is_default=body.is_default)
    await accounts.mark_check(conn, account["id"], True,
                              "signed in with Kaggle OAuth",
                              prepared.username)
    account = await accounts.get(conn, account["id"])
    await settings_store.drop(conn, key)
    await audit_store.write(
        conn, who.user_id, "compute.account_create", account["id"],
        {"provider": "kaggle", "label": account["label"], "kind": "oauth"})
    await conn.commit()
    return {"account": accounts.public(db_path, account),
            "check": {"ok": True, "detail": "signed in with Kaggle OAuth"}}
