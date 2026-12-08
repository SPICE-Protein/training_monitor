# SPDX-License-Identifier: AGPL-3.0-or-later

"""Dataset versions and diffs."""
from __future__ import annotations
from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...store import datasets as datasets_store
from .schemas import DatasetIn, DatasetVersionIn
from .access import _project, db, principal

router = APIRouter()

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
            conn, did, body.manifest, body.note,
            external_uri=body.external_uri, stats=body.stats,
            total_files=body.total_files, total_bytes=body.total_bytes)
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
