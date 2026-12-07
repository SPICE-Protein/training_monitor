# SPDX-License-Identifier: AGPL-3.0-or-later

"""The artifact storage backend: local disk, S3-compatible or Hugging Face."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import rbac
from ...store import settings as settings_store
from ...store import storage
from .access import _admin, db
from .schemas import StorageIn

router = APIRouter()


async def _config(conn) -> dict:
    return await settings_store.get(conn, "storage", {}) or {}


@router.get("/admin/storage")
async def admin_storage(who: rbac.Principal = Depends(_admin),
                        conn: AsyncSession = Depends(db)):
    return storage.public(await _config(conn))


@router.put("/admin/storage")
async def save_storage(body: StorageIn,
                       who: rbac.Principal = Depends(_admin),
                       conn: AsyncSession = Depends(db)):
    """Save the backend new artifact uploads use. Secrets never come back."""
    old = await _config(conn)
    old_s3 = old.get("s3") or {}
    old_hf = old.get("hf") or {}
    secret = body.s3.secret_key
    if secret is None:
        secret = str(old_s3.get("secret_key") or "")
    access = body.s3.access_key.strip() or str(old_s3.get("access_key") or "")
    token = body.hf.token
    if token is None:
        token = str(old_hf.get("token") or "")
    config = {
        "backend": body.backend.strip().lower(),
        "s3": {
            "bucket": body.s3.bucket.strip(),
            "prefix": body.s3.prefix.strip(),
            "region": body.s3.region.strip(),
            "endpoint": body.s3.endpoint.strip(),
            "access_key": access,
            "secret_key": str(secret or ""),
            "path_style": body.s3.path_style,
        },
        "hf": {
            "repo_id": body.hf.repo_id.strip(),
            "repo_type": body.hf.repo_type.strip().lower(),
            "prefix": body.hf.prefix.strip(),
            "token": str(token or ""),
        },
    }
    try:
        storage.validate(config)
    except storage.StorageError as exc:
        raise HTTPException(400, str(exc)) from exc
    await settings_store.put(conn, "storage", config)
    await conn.commit()
    return storage.public(config)


@router.post("/admin/storage/test")
async def test_storage(request: Request,
                       who: rbac.Principal = Depends(_admin),
                       conn: AsyncSession = Depends(db)):
    """Write, read and delete a tiny probe object on the saved backend."""
    config = await _config(conn)
    try:
        backend = storage.build(config, request.app.state.db_path)
        detail = await asyncio.to_thread(backend.check)
    except storage.StorageServiceError as exc:
        raise HTTPException(502, f"storage test failed: {exc}") from exc
    except storage.StorageError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - surface the service's message
        raise HTTPException(502, f"storage test failed: {exc}") from exc
    return {"ok": True, "backend": backend.name, **detail}
