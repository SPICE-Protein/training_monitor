# SPDX-License-Identifier: AGPL-3.0-or-later

"""LLM traces: spans, token counts, cost and human scores.

A caller posts spans from an OpenTelemetry-style exporter or its own wrapper,
with the fields every provider reports: trace id, span id, name, model,
start and end, token counts and cost. The trace view shows which prompt was
slow, which model was expensive, and whether a human rated the result.
"""
from __future__ import annotations

import json
import time
import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import row, rows, select_rows
from .models import LlmScore, LlmSpan

MAX_SPANS = 1000


def _float(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


async def ingest(conn, project_id: str, spans: list[dict],
                 run_id: str | None = None) -> int:
    if not isinstance(spans, list) or not spans:
        raise ValueError("spans must be a non-empty list")
    if len(spans) > MAX_SPANS:
        raise ValueError(f"at most {MAX_SPANS} spans per request")
    payload = []
    for span in spans:
        trace_id = str(span.get("trace_id") or "").strip()
        span_id = str(span.get("span_id") or "").strip()
        name = str(span.get("name") or "").strip()
        if not trace_id or not span_id or not name:
            raise ValueError("each span needs trace_id, span_id and name")
        payload.append({
            "id": uuid.uuid4().hex, "project_id": project_id,
            "trace_id": trace_id, "span_id": span_id,
            "parent_id": str(span.get("parent_id") or ""), "name": name,
            "kind": str(span.get("kind") or "llm"),
            "model": str(span.get("model") or ""),
            "status": str(span.get("status") or "ok"),
            "started_at": _float(span.get("started_at"), time.time()),
            "ended_at": (_float(span["ended_at"])
                         if span.get("ended_at") is not None else None),
            "input_tokens": _int(span.get("input_tokens")),
            "output_tokens": _int(span.get("output_tokens")),
            "cost": _float(span.get("cost")),
            "attributes": json.dumps(span.get("attributes") or {}),
            "run_id": run_id or span.get("run_id"),
        })
    stmt = sqlite_insert(LlmSpan).values(payload)
    stmt = stmt.on_conflict_do_update(
        index_elements=[LlmSpan.project_id, LlmSpan.trace_id, LlmSpan.span_id],
        set_={name: getattr(stmt.excluded, name) for name in (
            "name", "kind", "model", "status", "ended_at", "input_tokens",
            "output_tokens", "cost", "attributes", "run_id")})
    await conn.execute(stmt)
    return len(payload)


async def traces(conn, project_id: str, limit: int = 100) -> list[dict]:
    scores = select(func.count()).where(
        LlmScore.project_id == project_id,
        LlmScore.trace_id == LlmSpan.trace_id).scalar_subquery()
    average = select(func.avg(LlmScore.score)).where(
        LlmScore.project_id == project_id,
        LlmScore.trace_id == LlmSpan.trace_id).scalar_subquery()
    started = func.min(LlmSpan.started_at)
    result = await conn.execute(
        select(
            LlmSpan.trace_id.label("trace_id"),
            func.count().label("spans"),
            started.label("started_at"),
            func.max(func.coalesce(LlmSpan.ended_at, LlmSpan.started_at))
            .label("ended_at"),
            func.sum(LlmSpan.input_tokens).label("input_tokens"),
            func.sum(LlmSpan.output_tokens).label("output_tokens"),
            func.sum(LlmSpan.cost).label("cost"),
            func.max(LlmSpan.status).label("worst_status"),
            scores.label("scores"),
            average.label("avg_score"),
            func.group_concat(LlmSpan.model.distinct()).label("models"),
        ).where(LlmSpan.project_id == project_id)
        .group_by(LlmSpan.trace_id)
        .order_by(started.desc())
        .limit(max(1, min(limit, 500))))
    out = rows(result)
    for item in out:
        item["duration"] = max(0.0, (item["ended_at"] or 0)
                               - (item["started_at"] or 0))
    return out


async def trace(conn, project_id: str, trace_id: str) -> dict | None:
    result = await conn.execute(
        select_rows(LlmSpan).where(
            LlmSpan.project_id == project_id, LlmSpan.trace_id == trace_id)
        .order_by(LlmSpan.started_at, LlmSpan.span_id))
    spans = rows(result)
    if not spans:
        return None
    for item in spans:
        try:
            item["attributes"] = json.loads(item.get("attributes") or "{}")
        except ValueError:
            item["attributes"] = {}
    scored = rows(await conn.execute(
        select_rows(LlmScore).where(
            LlmScore.project_id == project_id,
            LlmScore.trace_id == trace_id).order_by(LlmScore.created_at)))
    return {"trace_id": trace_id, "spans": spans, "scores": scored}


async def score(conn, project_id: str, trace_id: str, value: float,
                span_id: str = "", comment: str = "",
                created_by: str | None = None) -> dict:
    exists = (await conn.execute(
        select(LlmSpan.id).where(
            LlmSpan.project_id == project_id,
            LlmSpan.trace_id == trace_id).limit(1))).first()
    if exists is None:
        raise ValueError("trace not found")
    if span_id:
        known = (await conn.execute(
            select(LlmSpan.id).where(
                LlmSpan.project_id == project_id,
                LlmSpan.trace_id == trace_id,
                LlmSpan.span_id == span_id))).first()
        if known is None:
            raise ValueError("span not found in this trace")
    item_id = uuid.uuid4().hex
    await conn.execute(sqlite_insert(LlmScore).values(
        id=item_id, project_id=project_id, trace_id=trace_id,
        span_id=span_id, score=float(value), comment=comment[:4000],
        created_by=created_by, created_at=time.time()))
    return {"id": item_id, "trace_id": trace_id, "span_id": span_id,
            "score": float(value), "comment": comment[:4000]}