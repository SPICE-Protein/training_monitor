# SPDX-License-Identifier: AGPL-3.0-or-later

import os

import pytest
from fastapi import HTTPException

from spice_monitor.server.api.artifacts import _artifact_limit
from spice_monitor.server.uploads import body_to_blob


class _Request:
    def __init__(self, chunks, headers=None):
        self.chunks = chunks
        self.headers = headers or {}
        self.read = 0

    async def stream(self):
        for chunk in self.chunks:
            self.read += len(chunk)
            yield chunk


async def test_no_limit_streams_a_large_body_to_disk(tmp_path):
    request = _Request([b"a" * (1 << 20)] * 3)
    sha, size = await body_to_blob(request, str(tmp_path / "m.db"), None)
    assert size == 3 << 20 and request.read == size
    blob = os.path.join(tmp_path, "blobs", sha[:2], sha)
    assert os.path.getsize(blob) == size


async def test_a_declared_size_over_the_limit_is_refused_before_reading(
        tmp_path):
    request = _Request([b"x" * 16], {"content-length": "16"})
    with pytest.raises(HTTPException) as exc:
        await body_to_blob(request, str(tmp_path / "m.db"), 8)
    assert exc.value.status_code == 413
    assert request.read == 0


async def test_a_body_that_grows_past_the_limit_is_refused(tmp_path):
    request = _Request([b"x" * 6, b"x" * 6])       # no content-length
    with pytest.raises(HTTPException) as exc:
        await body_to_blob(request, str(tmp_path / "m.db"), 8)
    assert exc.value.status_code == 413
    # The partial temporary file is removed, not left in the blob root.
    root = tmp_path / "blobs"
    assert not [name for name in os.listdir(root)
                if name.startswith(".in-")]


def test_the_artifact_cap_is_unlimited_unless_an_operator_sets_one(
        monkeypatch):
    monkeypatch.delenv("SPICE_MONITOR_ARTIFACT_MAX_BYTES", raising=False)
    assert _artifact_limit() is None
    monkeypatch.setenv("SPICE_MONITOR_ARTIFACT_MAX_BYTES", "1048576")
    assert _artifact_limit() == 1048576
    monkeypatch.setenv("SPICE_MONITOR_ARTIFACT_MAX_BYTES", "0")
    assert _artifact_limit() is None
