# SPDX-License-Identifier: AGPL-3.0-or-later

"""Stream request bodies into the blob store or a remote backend.

Images and artifacts are posted as the request body rather than multipart,
which keeps the stdlib client simple. Reading `request.body()` would hold the
whole file in memory and in the event loop; a model checkpoint is large enough
for that to matter, so the bytes go to a temporary file while they are hashed
and the blob is moved into place only after the size limit passed.

A body can also arrive in pieces. A reverse proxy in front of the monitor may
refuse a single request over a fixed size (Cloudflare's default is 100 MiB),
so the client opens an upload session, sends numbered offsets, and finishes
once the last piece landed. The pieces are concatenated on disk and hashed in
one pass at the end, which is cheaper than carrying a hash state across
requests and makes a resumed upload correct after a restart.

The temporary file is always on the monitor's disk. A remote backend then
receives the finished file and the local copy is dropped, so the monitor needs
room for one upload while it is in flight, not for every artifact.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import uuid

from fastapi import HTTPException, Request

from ..store import blobs, storage

CHUNK = 1 << 20
UPLOAD_CHUNK = 16 << 20
UPLOAD_TTL = 24 * 3600
UPLOAD_ID = re.compile(r"^[0-9a-f]{32}$")


async def _receive(request: Request, db_path: str,
                   max_bytes: int | None = None) -> tuple[str, int, str]:
    """Hash and spool the body; return `(sha256, size, temp path)`."""
    declared = request.headers.get("content-length", "")
    if max_bytes is not None and declared.isdigit() \
            and int(declared) > max_bytes:
        raise HTTPException(413, f"body is limited to {max_bytes} bytes")
    root = blobs.root_for(db_path)
    os.makedirs(root, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=root, prefix=".in-")
    digest = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(fd, "wb") as f:
            async for chunk in request.stream():
                if not chunk:
                    continue
                size += len(chunk)
                if max_bytes is not None and size > max_bytes:
                    raise HTTPException(
                        413, f"body is limited to {max_bytes} bytes")
                digest.update(chunk)
                f.write(chunk)
        if not size:
            raise HTTPException(400, "empty body")
        return digest.hexdigest(), size, temp
    except BaseException:
        _unlink(temp)
        raise


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


async def file_to_storage(path: str, sha: str, backend,
                          keep: bool = False) -> str:
    """Move or copy a finished file to `backend`; return its URI.

    `keep` leaves the source in place for a chunked session: the registry
    insert can still fail after the bytes landed, and the retry would
    otherwise find the assembled file gone.
    """
    if backend.scheme == "blob":
        if keep:
            await asyncio.to_thread(_link_into_blobs, backend, path, sha)
        else:
            await asyncio.to_thread(backend.put_file, path, sha)
        return backend.uri(sha)
    key = storage.content_key(sha)
    await asyncio.to_thread(backend.put_file, path, key)
    # Only drop the assembled file after the backend accepted it; a failed
    # finish keeps the session so the caller can retry without re-uploading.
    if not keep:
        _unlink(path)
    return backend.uri(key)


def _link_into_blobs(backend, path: str, sha: str) -> None:
    dest = blobs.blob_path(backend.root, sha)
    if os.path.exists(dest):
        return
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    try:
        os.link(path, dest)
    except OSError:
        # A different filesystem cannot hardlink; one copy is still cheaper
        # than asking the client to send the file again.
        shutil.copyfile(path, dest)


async def body_to_blob(request: Request, db_path: str,
                       max_bytes: int | None = None) -> tuple[str, int]:
    """Store the body as a local blob and return `(sha256, size)`.

    `max_bytes=None` means no limit: a checkpoint is routinely larger than
    any fixed cap, and the body goes to disk a chunk at a time, so its size
    costs disk rather than memory. A declared Content-Length over a limit
    is still refused before reading.
    """
    sha, size, temp = await _receive(request, db_path, max_bytes)
    root = blobs.root_for(db_path)
    dest = blobs.blob_path(root, sha)
    if os.path.exists(dest):
        _unlink(temp)
    else:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        os.replace(temp, dest)
    return sha, size


async def body_to_storage(request: Request, db_path: str, backend,
                          max_bytes: int | None = None) -> tuple[str, int, str]:
    """Store the body on `backend`; return `(sha256, size, uri)`.

    Local uploads keep the existing content-addressed layout. A remote
    backend gets the same `ab/sha` key under its prefix, so equal bytes land
    in one object there too.
    """
    sha, size, temp = await _receive(request, db_path, max_bytes)
    uri = await file_to_storage(temp, sha, backend)
    return sha, size, uri


# ---------------------------------------------------------- chunked uploads
def _upload_root(db_path: str) -> str:
    return os.path.join(blobs.root_for(db_path), ".uploads")


def _session(db_path: str, upload_id: str) -> str:
    if not UPLOAD_ID.match(upload_id or ""):
        raise HTTPException(404, "upload session not found")
    path = os.path.join(_upload_root(db_path), upload_id)
    if not os.path.isdir(path):
        raise HTTPException(404, "upload session not found")
    return path


def _read_meta(folder: str) -> dict:
    try:
        with open(os.path.join(folder, "meta.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "upload session not found") from exc


def _sweep(db_path: str) -> None:
    """Remove sessions nobody finished; a restart must not leak disk."""
    root = _upload_root(db_path)
    try:
        entries = os.listdir(root)
    except OSError:
        return
    cutoff = time.time() - UPLOAD_TTL
    for name in entries:
        folder = os.path.join(root, name)
        try:
            stamp = os.path.getmtime(folder)
            part = os.path.join(folder, "data.part")
            if os.path.exists(part):
                # Appending updates the file, not the directory; a slow
                # upload is not abandoned just because it started long ago.
                stamp = max(stamp, os.path.getmtime(part))
            if stamp < cutoff:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            continue


def start_upload(db_path: str, project_id: str, filename: str = "",
                 mime: str = "", size: int | None = None) -> dict:
    """Open a chunked upload and return its id and chunk size."""
    _sweep(db_path)
    upload_id = uuid.uuid4().hex
    folder = os.path.join(_upload_root(db_path), upload_id)
    os.makedirs(folder, exist_ok=True)
    meta = {"project_id": project_id, "filename": filename[:255],
            "mime": mime[:255], "size": int(size) if size else None,
            "created_at": time.time()}
    with open(os.path.join(folder, "meta.json"), "w",
              encoding="utf-8") as handle:
        json.dump(meta, handle)
    with open(os.path.join(folder, "data.part"), "wb"):
        pass
    return {"id": upload_id, "chunk_size": UPLOAD_CHUNK,
            "expires_at": meta["created_at"] + UPLOAD_TTL}


def upload_status(db_path: str, upload_id: str,
                  project_id: str = "") -> dict:
    folder = _session(db_path, upload_id)
    meta = _read_meta(folder)
    if project_id and meta.get("project_id") != project_id:
        raise HTTPException(404, "upload session not found")
    return {"id": upload_id, "chunk_size": UPLOAD_CHUNK,
            "received": os.path.getsize(os.path.join(folder, "data.part")),
            "size": meta.get("size"),
            "expires_at": float(meta.get("created_at") or 0) + UPLOAD_TTL}


async def append_chunk(db_path: str, upload_id: str, offset: int,
                       request: Request, project_id: str = "") -> dict:
    """Append one piece at `offset`; a mismatch returns the bytes on hand."""
    folder = _session(db_path, upload_id)
    meta = _read_meta(folder)
    if project_id and meta.get("project_id") != project_id:
        raise HTTPException(404, "upload session not found")
    part = os.path.join(folder, "data.part")
    current = os.path.getsize(part)
    if offset != current:
        raise HTTPException(409, {
            "detail": "upload offset does not match the bytes received",
            "received": current})
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > UPLOAD_CHUNK:
        raise HTTPException(413, f"a chunk is limited to {UPLOAD_CHUNK} bytes")
    written = 0
    try:
        with open(part, "ab") as handle:
            async for chunk in request.stream():
                if not chunk:
                    continue
                written += len(chunk)
                if written > UPLOAD_CHUNK:
                    raise HTTPException(
                        413, f"a chunk is limited to {UPLOAD_CHUNK} bytes")
                handle.write(chunk)
        if not written:
            raise HTTPException(400, "empty chunk")
        return {"id": upload_id, "received": current + written}
    except BaseException:
        # Never leave half a chunk: the next retry sends the same offset.
        try:
            os.truncate(part, current)
        except OSError:
            pass
        raise


def finish_upload(db_path: str, upload_id: str,
                  project_id: str = "") -> tuple[dict, str, int, str]:
    """Hash the assembled file; return `(meta, sha256, size, path)`."""
    folder = _session(db_path, upload_id)
    meta = _read_meta(folder)
    if project_id and meta.get("project_id") != project_id:
        raise HTTPException(404, "upload session not found")
    part = os.path.join(folder, "data.part")
    digest = hashlib.sha256()
    size = 0
    with open(part, "rb") as handle:
        while True:
            block = handle.read(CHUNK)
            if not block:
                break
            size += len(block)
            digest.update(block)
    if not size:
        raise HTTPException(400, "the upload is empty")
    expected = meta.get("size")
    if expected and size != int(expected):
        raise HTTPException(
            409, f"the upload has {size} bytes but {expected} were announced")
    return meta, digest.hexdigest(), size, part


def drop_upload(db_path: str, upload_id: str,
                project_id: str = "") -> None:
    try:
        folder = _session(db_path, upload_id)
        meta = _read_meta(folder)
        if project_id and meta.get("project_id") != project_id:
            return
        shutil.rmtree(folder, ignore_errors=True)
    except HTTPException:
        return
