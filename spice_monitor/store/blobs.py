# SPDX-License-Identifier: AGPL-3.0-or-later

"""Content addressed storage for images and other run files.

The key is the sha256 of the bytes, so logging the same figure at several
steps stores one copy. Files sit in `blobs/<first two hex>/<sha>` next to the
database: backing up `var/` keeps the numbers and the pictures together.
"""
from __future__ import annotations

import os


def root_for(db_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), "blobs")


def blob_path(root: str, sha: str) -> str:
    return os.path.join(root, sha[:2], sha)


def read(root: str, sha: str) -> bytes | None:
    try:
        with open(blob_path(root, sha), "rb") as f:
            return f.read()
    except OSError:
        return None


def exists(root: str, sha: str) -> bool:
    return os.path.exists(blob_path(root, sha))