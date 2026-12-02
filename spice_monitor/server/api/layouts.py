# SPDX-License-Identifier: AGPL-3.0-or-later

"""Saved dashboard layouts."""
from __future__ import annotations
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...store import layouts as layouts_store
from .. import panels
from .schemas import LayoutIn
from .access import _project, db, principal

router = APIRouter()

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
