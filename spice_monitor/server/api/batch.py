# SPDX-License-Identifier: AGPL-3.0-or-later

"""In-process HTTP GET batching to cut round-trips over high-latency tunnels."""
from __future__ import annotations

import asyncio
import json
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter()

MAX_BATCH = 25


class BatchItem(BaseModel):
    id: str = ""
    method: str = "GET"
    path: str


class BatchIn(BaseModel):
    requests: list[BatchItem] = Field(default_factory=list)


async def _call_asgi(app, raw_path: str, headers: list[tuple[bytes, bytes]]) -> dict:
    parsed = urlsplit(raw_path)
    path = parsed.path
    if not path.startswith("/api/v1/") or path == "/api/v1/batch":
        return {"status": 400, "body": {"detail": "batch only supports /api/v1/* GET paths"}}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": parsed.query.encode("latin-1"),
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 0),
        "server": ("internal", 80),
    }
    status_code = 500
    chunks: list[bytes] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = int(message["status"])
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body") or b"")

    await app(scope, receive, send)
    raw = b"".join(chunks)
    if not raw:
        return {"status": status_code, "body": None}
    try:
        return {"status": status_code, "body": json.loads(raw)}
    except ValueError:
        return {"status": status_code, "body": {"detail": raw.decode("utf-8", "replace")}}


@router.post("/batch")
async def run_batch(body: BatchIn, request: Request):
    """Execute up to 25 `/api/v1/*` GET requests in one HTTP round-trip."""
    if len(body.requests) > MAX_BATCH:
        raise HTTPException(400, f"batch supports at most {MAX_BATCH} requests")
    forward_headers: list[tuple[bytes, bytes]] = [(b"accept", b"application/json")]
    for key in ("authorization", "cookie"):
        val = request.headers.get(key)
        if val:
            forward_headers.append((key.encode("latin-1"), val.encode("latin-1")))

    async def one(idx: int, item: BatchItem) -> dict:
        rid = item.id or str(idx)
        if item.method.upper() != "GET":
            return {"id": rid, "status": 405,
                    "body": {"detail": "batch only allows GET"}}
        res = await _call_asgi(request.app, item.path, forward_headers)
        return {"id": rid, **res}

    responses = await asyncio.gather(
        *(one(i, item) for i, item in enumerate(body.requests)))
    return {"responses": list(responses)}
