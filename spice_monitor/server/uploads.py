# SPDX-License-Identifier: AGPL-3.0-or-later

"""Stream a raw request body into the content-addressed blob store.

Images and artifacts are posted as the request body rather than multipart,
which keeps the stdlib client simple. Reading `request.body()` would hold the
whole file in memory and in the event loop; a model checkpoint is large enough
for that to matter, so the bytes go to a temporary file while they are hashed
and the blob is moved into place only after the size limit passed.
"""
from __future__ import annotations

import hashlib
import os
import tempfile

from fastapi import HTTPException, Request

from ..store import blobs

CHUNK = 1 << 20


async def body_to_blob(request: Request, db_path: str,
                       max_bytes: int | None = None) -> tuple[str, int]:
    """Store the body as a blob and return `(sha256, size)`.

    `max_bytes=None` means no limit: a checkpoint is routinely larger than
    any fixed cap, and the body goes to disk a chunk at a time, so its size
    costs disk rather than memory. A declared Content-Length over a limit
    is still refused before reading.
    """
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
        sha = digest.hexdigest()
        dest = blobs.blob_path(root, sha)
        if os.path.exists(dest):
            os.unlink(temp)
        else:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            os.replace(temp, dest)
        return sha, size
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
