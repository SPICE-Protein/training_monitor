# SPDX-License-Identifier: AGPL-3.0-or-later

"""Account rows, their credential directories, and job-time resolution.

A project names an account by id or label in `exec.account`. When it names
none, the provider's default account is used; when there is no account at
all, the adapter keeps its old behaviour and reads the host's own login
(`~/.kaggle`, Application Default Credentials). That fallback is what lets
an existing deployment upgrade without being forced to move its
credentials.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass

from sqlalchemy import delete as sql_delete, select, update as sql_update

from ..store.db import row as as_row, rows as as_rows, select_rows
from ..store.models import ComputeAccount

PROVIDERS = ("kaggle", "colab")

# File names inside an account directory. `home/.kaggle` is a real HOME for
# the kaggle CLI; the newer package reads `~/.kaggle/credentials.json`
# directly, ignoring KAGGLE_CONFIG_DIR, so the adapter points HOME here.
KAGGLE_JSON = "home/.kaggle/kaggle.json"
KAGGLE_TOKEN = "home/.kaggle/access_token"
KAGGLE_OAUTH = "home/.kaggle/credentials.json"
COLAB_CREDENTIALS = "colab/credentials.json"


@dataclass
class Prepared:
    """What a provider module produces before the row exists."""

    kind: str = ""
    username: str = ""
    files: dict[str, bytes] | None = None


def root(db_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), "compute")


def account_dir(db_path: str, account_id: str) -> str:
    return os.path.join(root(db_path), account_id)


def kaggle_home(db_path: str, account_id: str) -> str:
    return os.path.join(account_dir(db_path, account_id), "home")


def kaggle_config_dir(db_path: str, account_id: str) -> str:
    return os.path.join(kaggle_home(db_path, account_id), ".kaggle")


def colab_credentials_path(db_path: str, account_id: str) -> str:
    return os.path.join(account_dir(db_path, account_id), COLAB_CREDENTIALS)


def _private_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def write_secret(path: str, data: bytes) -> None:
    """Replace a credential file atomically, readable only by its owner."""
    folder = os.path.dirname(path)
    _private_dir(folder)
    handle, temp = tempfile.mkstemp(dir=folder, prefix=".cred-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except BaseException:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise


def kind_of(db_path: str, account: dict) -> str:
    folder = account_dir(db_path, account["id"])
    if account["provider"] == "kaggle":
        if os.path.isfile(os.path.join(folder, KAGGLE_OAUTH)):
            return "oauth"
        if os.path.isfile(os.path.join(folder, KAGGLE_TOKEN)):
            return "token"
        if os.path.isfile(os.path.join(folder, KAGGLE_JSON)):
            return "key"
    elif account["provider"] == "colab":
        path = os.path.join(folder, COLAB_CREDENTIALS)
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as stream:
                    stored = json.load(stream)
            except (OSError, ValueError):
                return "oauth"
            method = str(stored.get("method") or "") if isinstance(
                stored, dict) else ""
            return method if method in ("oauth", "adc") else "oauth"
    return ""


def public(db_path: str, account: dict) -> dict:
    """The shape every endpoint returns: never a secret."""
    return {
        "id": account["id"],
        "provider": account["provider"],
        "label": account["label"],
        "username": account["username"],
        "is_default": bool(account["is_default"]),
        "kind": kind_of(db_path, account),
        "created_at": account["created_at"],
        "updated_at": account["updated_at"],
        "last_checked_at": account["last_checked_at"],
        "last_status": account["last_status"],
        "last_error": account["last_error"],
    }


async def list_accounts(conn) -> list[dict]:
    return as_rows(await conn.execute(
        select_rows(ComputeAccount).order_by(
            ComputeAccount.provider, ComputeAccount.is_default.desc(),
            ComputeAccount.created_at)))


async def get(conn, account_id: str) -> dict | None:
    return as_row(await conn.execute(
        select_rows(ComputeAccount).where(ComputeAccount.id == account_id)))


async def _by_label(conn, provider: str, label: str) -> dict | None:
    found = as_rows(await conn.execute(
        select_rows(ComputeAccount).where(
            ComputeAccount.provider == provider,
            ComputeAccount.label == label).order_by(
                ComputeAccount.is_default.desc(),
                ComputeAccount.created_at)))
    return found[0] if found else None


async def find(conn, which: str, provider: str = "") -> dict | None:
    """An account by id first, then by label.

    The label path is checked against the provider the adapter belongs to,
    so a mislabelled account cannot silently hand Kaggle a Colab credential.
    """
    which = (which or "").strip()
    if not which:
        return None
    found = await get(conn, which)
    if found is not None:
        return found
    if provider:
        return await _by_label(conn, provider, which)
    return None


async def default_for(conn, provider: str) -> dict | None:
    found = as_rows(await conn.execute(
        select_rows(ComputeAccount).where(
            ComputeAccount.provider == provider,
            ComputeAccount.is_default == 1).order_by(
                ComputeAccount.created_at).limit(1)))
    if found:
        return found[0]
    # A provider with exactly one account need not have the flag; treating it
    # as the default keeps a half-configured deployment working.
    found = as_rows(await conn.execute(
        select_rows(ComputeAccount).where(
            ComputeAccount.provider == provider).order_by(
                ComputeAccount.created_at).limit(2)))
    return found[0] if len(found) == 1 else None


async def _unique_label(conn, provider: str, wanted: str) -> str:
    # Labels are resolved only within a provider, but a duplicate across
    # providers would still be confusing in a dropdown.
    base = (wanted or "").strip() or f"{provider} account"
    label, number = base, 1
    while (await _by_label(conn, provider, label) is not None
           or await _label_anywhere(conn, label)):
        number += 1
        label = f"{base} ({number})"
    return label


async def _label_anywhere(conn, label: str) -> bool:
    return (await conn.execute(
        select(ComputeAccount.id).where(
            ComputeAccount.label == label).limit(1))).scalar_one_or_none() is not None


async def create(conn, db_path: str, provider: str, prepared: Prepared,
                 label: str = "", is_default: bool = False) -> dict:
    """Write the credential files, then the row.

    The directory is created before the insert so a failed insert leaves an
    orphan directory at worst; a row without files would be a broken account
    the UI cannot repair.
    """
    provider = (provider or "").lower()
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}")
    if not prepared.files:
        raise ValueError("no credentials to store")
    account_id = uuid.uuid4().hex
    folder = account_dir(db_path, account_id)
    try:
        # The account root is private even before the first leaf exists;
        # `makedirs` alone would leave it at the umask's 755.
        _private_dir(folder)
        for name, body in prepared.files.items():
            write_secret(os.path.join(folder, name), body)
        existing = await conn.execute(
            select(ComputeAccount.id).where(
                ComputeAccount.provider == provider).limit(1))
        first = existing.scalar_one_or_none() is None
        now = time.time()
        await conn.execute(
            ComputeAccount.__table__.insert().values(
                id=account_id, provider=provider,
                label=await _unique_label(conn, provider, label),
                username=(prepared.username or "")[:200],
                is_default=1 if (is_default or first) else 0,
                created_at=now, updated_at=now,
                last_status="unchecked", last_error=""))
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    if is_default:
        await set_default(conn, account_id)
    return await get(conn, account_id)


async def set_default(conn, account_id: str) -> None:
    account = await get(conn, account_id)
    if account is None:
        return
    await conn.execute(sql_update(ComputeAccount).where(
        ComputeAccount.provider == account["provider"]).values(is_default=0))
    await conn.execute(sql_update(ComputeAccount).where(
        ComputeAccount.id == account_id).values(
            is_default=1, updated_at=time.time()))


async def update(conn, account_id: str, *, label: str | None = None,
                 is_default: bool | None = None) -> dict | None:
    account = await get(conn, account_id)
    if account is None:
        return None
    values: dict = {"updated_at": time.time()}
    if label is not None:
        wanted = label.strip()
        if not wanted:
            raise ValueError("label cannot be empty")
        values["label"] = await _unique_label(
            conn, account["provider"], wanted)
    if is_default:
        await set_default(conn, account_id)
    await conn.execute(sql_update(ComputeAccount).where(
        ComputeAccount.id == account_id).values(**values))
    return await get(conn, account_id)


async def remove(conn, db_path: str, account_id: str) -> bool:
    account = await get(conn, account_id)
    if account is None:
        return False
    await conn.execute(sql_delete(ComputeAccount).where(
        ComputeAccount.id == account_id))
    if account["is_default"]:
        replacement = as_rows(await conn.execute(
            select_rows(ComputeAccount).where(
                ComputeAccount.provider == account["provider"]).order_by(
                    ComputeAccount.created_at).limit(1)))
        if replacement:
            await set_default(conn, replacement[0]["id"])
    shutil.rmtree(account_dir(db_path, account_id), ignore_errors=True)
    return True


async def mark_check(conn, account_id: str, ok: bool, detail: str = "",
                     username: str = "") -> None:
    values = {
        "last_checked_at": time.time(),
        "last_status": "ok" if ok else "error",
        "last_error": "" if ok else (detail or "check failed")[:1000],
        "updated_at": time.time(),
    }
    if username:
        values["username"] = username[:200]
    await conn.execute(sql_update(ComputeAccount).where(
        ComputeAccount.id == account_id).values(**values))


async def resolve_exec(conn, db_path: str, provider: str,
                       exec_cfg: dict) -> dict:
    """Point an adapter config at the account it should use.

    Returns a copy; the project config on disk keeps only the account id or
    label the user chose. With no accounts for the provider, the config is
    returned unchanged and the adapter reads the host login as before.
    """
    provider = (provider or "").lower()
    out = dict(exec_cfg or {})
    if provider not in PROVIDERS:
        return out
    wanted = str(out.get("account") or "").strip()
    if wanted:
        account = await find(conn, wanted, provider)
        if account is None:
            raise ValueError(f"compute account {wanted!r} was not found")
        if account["provider"] != provider:
            raise ValueError(
                f"account {account['label']!r} is a {account['provider']} "
                f"account, not {provider}")
    else:
        account = await default_for(conn, provider)
        if account is None:
            return out
    out["account_id"] = account["id"]
    out["account_label"] = account["label"]
    out["account_username"] = account["username"]
    if provider == "kaggle":
        out["kaggle_home"] = kaggle_home(db_path, account["id"])
        out["kaggle_config_dir"] = kaggle_config_dir(db_path, account["id"])
    else:
        out["colab_credentials"] = colab_credentials_path(
            db_path, account["id"])
    return out
