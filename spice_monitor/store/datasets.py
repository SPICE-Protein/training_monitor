# SPDX-License-Identifier: AGPL-3.0-or-later

"""Versioned file manifests for training data.

A dataset is a name; a version is a manifest of `{path, sha256, size}` rows.
The version is identified by a digest over the sorted rows, so the same
contents registered twice returns the existing version instead of a new one,
and two versions can be diffed exactly without reading any file.

Byte storage stays wherever the data already lives. The registry records
what a training run consumed, so lineage and reproducibility have an exact
manifest.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select

from .db import row as as_row, rows as as_rows, select_rows
from .models import Dataset, DatasetVersion

MAX_FILES = 50000


def _digest(manifest: list[dict]) -> str:
    canonical = "\n".join(f"{row['path']}\t{row['sha256']}\t{row.get('size', 0)}"
                          for row in manifest)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _normalise(manifest: list[dict]) -> list[dict]:
    out, seen = [], set()
    for item in manifest:
        path = str(item.get("path") or "").strip().lstrip("/")
        sha = str(item.get("sha256") or "").strip().lower()
        if not path or not sha:
            raise ValueError("each manifest row needs path and sha256")
        if path in seen:
            raise ValueError(f"duplicate path {path!r}")
        if len(sha) != 64 or any(ch not in "0123456789abcdef" for ch in sha):
            raise ValueError(f"sha256 for {path!r} is not 64 hex characters")
        seen.add(path)
        out.append({"path": path, "sha256": sha,
                    "size": int(item.get("size") or 0)})
    if len(out) > MAX_FILES:
        raise ValueError(f"a manifest holds at most {MAX_FILES} files")
    out.sort(key=lambda row: row["path"])
    return out


def _decode_version(item: dict | None) -> dict | None:
    if item is None:
        return None
    try:
        item["manifest"] = json.loads(item.get("manifest") or "[]")
    except ValueError:
        item["manifest"] = []
    try:
        item["stats"] = json.loads(item.get("stats") or "{}")
    except ValueError:
        item["stats"] = {}
    return item


async def create(conn, project_id: str, name: str, description: str = "",
                 created_by: str | None = None) -> dict:
    existing = await get_by_name(conn, project_id, name)
    if existing:
        return existing
    dataset_id = uuid.uuid4().hex
    conn.add(Dataset(id=dataset_id, project_id=project_id, name=name.strip(),
                     description=description, created_by=created_by,
                     created_at=time.time()))
    await conn.flush()
    return await get(conn, dataset_id) or {}


async def get(conn, dataset_id: str) -> dict | None:
    out = as_row(await conn.execute(
        select_rows(Dataset).where(Dataset.id == dataset_id)))
    if out is None:
        return None
    out["versions"] = [
        _decode_version(v) for v in as_rows(await conn.execute(
            select_rows(DatasetVersion).where(
                DatasetVersion.dataset_id == dataset_id)
            .order_by(DatasetVersion.version.desc())))]
    out["latest"] = out["versions"][0] if out["versions"] else None
    return out


async def get_by_name(conn, project_id: str, name: str) -> dict | None:
    dataset_id = (await conn.execute(
        select(Dataset.id).where(Dataset.project_id == project_id,
                                 Dataset.name == name))).scalar_one_or_none()
    return await get(conn, dataset_id) if dataset_id else None


async def list_datasets(conn, project_id: str, limit: int = 200) -> list[dict]:
    ids = list((await conn.execute(
        select(Dataset.id).where(Dataset.project_id == project_id)
        .order_by(Dataset.created_at.desc())
        .limit(max(1, min(limit, 500))))).scalars().all())
    out = []
    for dataset_id in ids:
        item = await get(conn, dataset_id) or {}
        item.pop("versions", None)
        latest = item.get("latest")
        item["latest"] = ({"version": latest["version"],
                           "digest": latest["digest"],
                           "n_files": latest["n_files"], "size": latest["size"],
                           "created_at": latest["created_at"]}
                          if latest else None)
        item["n_versions"] = int((await conn.execute(
            select(func.count()).select_from(DatasetVersion).where(
                DatasetVersion.dataset_id == dataset_id))).scalar() or 0)
        out.append(item)
    return out


async def add_version(conn, dataset_id: str, manifest: list[dict],
                      note: str = "", *, external_uri: str = "",
                      stats: dict | None = None,
                      total_files: int | None = None,
                      total_bytes: int | None = None) -> tuple[dict, bool]:
    """Insert a version. Returns (version, created); identical contents dedupe."""
    external_uri = str(external_uri or "").strip()
    stats = dict(stats or {})
    if manifest:
        manifest = _normalise(manifest)
        digest = _digest(manifest)
        n_files = len(manifest)
        size = sum(row["size"] for row in manifest)
    elif external_uri:
        manifest = []
        n_files = int(total_files or 0)
        size = int(total_bytes or 0)
        payload = json.dumps({"external_uri": external_uri, "n_files": n_files,
                              "size": size, "stats": stats}, sort_keys=True)
        digest = hashlib.sha256(payload.encode()).hexdigest()
    else:
        raise ValueError("either manifest or external_uri is required")
    existing = as_row(await conn.execute(
        select_rows(DatasetVersion).where(
            DatasetVersion.dataset_id == dataset_id,
            DatasetVersion.digest == digest)))
    if existing is not None:
        return _decode_version(existing) or {}, False
    top = (await conn.execute(
        select(func.max(DatasetVersion.version)).where(
            DatasetVersion.dataset_id == dataset_id))).scalar()
    version = int(top or 0) + 1
    conn.add(DatasetVersion(
        id=uuid.uuid4().hex, dataset_id=dataset_id, version=version,
        digest=digest, manifest=json.dumps(manifest), n_files=n_files,
        size=size, external_uri=external_uri, stats=json.dumps(stats),
        note=note, created_at=time.time()))
    await conn.flush()
    return await get_version(conn, dataset_id, version) or {}, True


async def get_version(conn, dataset_id: str,
                      version: int | str) -> dict | None:
    stmt = select_rows(DatasetVersion).where(
        DatasetVersion.dataset_id == dataset_id)
    if isinstance(version, int) or str(version).isdigit():
        stmt = stmt.where((DatasetVersion.version == int(version))
                          | (DatasetVersion.id == str(version)))
    else:
        stmt = stmt.where(DatasetVersion.id == str(version))
    return _decode_version(as_row(await conn.execute(stmt)))


def diff(old: dict, new: dict) -> dict:
    """Exact file-level difference between two manifests."""
    left = {row["path"]: row for row in old.get("manifest") or []}
    right = {row["path"]: row for row in new.get("manifest") or []}
    added = [right[path] for path in sorted(right.keys() - left.keys())]
    removed = [left[path] for path in sorted(left.keys() - right.keys())]
    changed = [{"path": path, "old": left[path], "new": right[path]}
               for path in sorted(left.keys() & right.keys())
               if left[path]["sha256"] != right[path]["sha256"]]
    return {
        "from": {"version": old["version"], "digest": old["digest"]},
        "to": {"version": new["version"], "digest": new["digest"]},
        "added": added, "removed": removed, "changed": changed,
        "counts": {"added": len(added), "removed": len(removed),
                   "changed": len(changed)},
    }


async def delete(conn, dataset_id: str) -> None:
    await conn.execute(sql_delete(DatasetVersion).where(
        DatasetVersion.dataset_id == dataset_id))
    await conn.execute(sql_delete(Dataset).where(Dataset.id == dataset_id))