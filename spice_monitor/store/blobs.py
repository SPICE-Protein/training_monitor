# SPDX-License-Identifier: AGPL-3.0-or-later

"""Content addressed storage for images and other run files.

The key is the sha256 of the bytes, so logging the same figure at several
steps stores one copy. Files sit in `blobs/<first two hex>/<sha>` next to the
database: backing up `var/` keeps the numbers and the pictures together.
"""
from __future__ import annotations

import hashlib
import os
import tempfile


def root_for(db_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), "blobs")


def blob_path(root: str, sha: str) -> str:
    return os.path.join(root, sha[:2], sha)


def put(root: str, data: bytes) -> str:
    """Write bytes once and return their sha256 hex digest."""
    sha = hashlib.sha256(data).hexdigest()
    dest = blob_path(root, sha)
    if os.path.exists(dest):
        return sha
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    # Write beside the target first: a crash must not leave a short blob that
    # a later `put` sees and skips.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest), prefix=".in-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return sha


def read(root: str, sha: str) -> bytes | None:
    try:
        with open(blob_path(root, sha), "rb") as f:
            return f.read()
    except OSError:
        return None


def exists(root: str, sha: str) -> bool:
    return os.path.exists(blob_path(root, sha))