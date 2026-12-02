# SPDX-License-Identifier: AGPL-3.0-or-later

"""The monitor SSH key and key exchange with Slurm login nodes."""
from __future__ import annotations
import asyncio
from fastapi import APIRouter, Depends, HTTPException, Request
from ...auth import rbac
from .schemas import SshExchangeIn, SshImportIn, SshTestIn
from .access import _admin

router = APIRouter()

# --------------------------------------------------------------- admin ssh
@router.get("/admin/ssh")
async def admin_ssh(request: Request, who: rbac.Principal = Depends(_admin)):
    from .. import ssh
    data_dir = request.app.state.data_dir
    try:
        key = await asyncio.to_thread(ssh.public_key, data_dir)
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(500, f"could not create the key: {exc}") from exc
    return {"public_key": key, "path": ssh.key_path(data_dir),
            "origin": ssh.origin(data_dir)}


@router.post("/admin/ssh/rotate")
async def rotate_ssh(request: Request,
                     who: rbac.Principal = Depends(_admin)):
    from .. import ssh
    try:
        key = await asyncio.to_thread(ssh.rotate, request.app.state.data_dir)
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(500, f"could not rotate the key: {exc}") from exc
    return {"public_key": key, "origin": "generated"}


@router.post("/admin/ssh/test")
async def test_ssh(body: SshTestIn, request: Request,
                   who: rbac.Principal = Depends(_admin)):
    """Check that the monitor key can log in, before a project relies on it."""
    from .. import ssh
    return await asyncio.to_thread(ssh.check_login, body.host,
                                   request.app.state.data_dir)


@router.post("/admin/ssh/import")
async def import_ssh(body: SshImportIn, request: Request,
                     who: rbac.Principal = Depends(_admin)):
    """Store a private key that was generated on a cluster."""
    from .. import ssh
    try:
        key = await asyncio.to_thread(ssh.import_private_key,
                                      request.app.state.data_dir,
                                      body.private_key, body.public_key)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (OSError, RuntimeError) as exc:
        raise HTTPException(500, f"could not import the key: {exc}") from exc
    return {"public_key": key, "origin": "imported"}


@router.post("/admin/ssh/install")
async def install_ssh_key(body: SshExchangeIn, request: Request,
                          who: rbac.Principal = Depends(_admin)):
    """Append the monitor's public key to a login node's authorized_keys."""
    from .. import ssh
    return await asyncio.to_thread(
        ssh.install_public_key, body.host, request.app.state.data_dir,
        identity=body.identity, password=body.password)


@router.post("/admin/ssh/fetch")
async def fetch_ssh_key(body: SshExchangeIn, request: Request,
                        who: rbac.Principal = Depends(_admin)):
    """Copy a private key from a login node into the monitor."""
    from .. import ssh
    return await asyncio.to_thread(
        ssh.fetch_private_key, body.host, request.app.state.data_dir,
        body.remote_path, identity=body.identity, password=body.password)
