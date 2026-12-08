# SPDX-License-Identifier: AGPL-3.0-or-later

"""Protocol compatibility endpoints: MLflow Tracking REST & OTLP /v1/traces."""
from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import rbac
from ...store import llm as llm_store
from ...store import metrics as metrics_store
from ...store import runs as runs_store
from .access import _project, _run, db, principal

router = APIRouter()

_MLFLOW_STATUS = {
    "RUNNING": "running",
    "SCHEDULED": "running",
    "FINISHED": "finished",
    "FAILED": "failed",
    "KILLED": "canceled",
}


@router.post("/api/2.0/mlflow/runs/create")
async def mlflow_create_run(request: Request,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    body = await request.json()
    pid = str(body.get("experiment_id") or "").strip()
    if not pid:
        raise HTTPException(400, "experiment_id (project_id) is required")
    await _project(conn, who, pid, "ingest")
    run_name = str(body.get("run_name") or "").strip()
    key = run_name or f"mlflow-{uuid.uuid4().hex[:8]}"
    tags = [str(t.get("value") or t.get("key") or "")
            for t in (body.get("tags") or []) if isinstance(t, dict)]
    run_id = await runs_store.upsert(
        conn, pid, key, name=run_name or key, tags=[t for t in tags if t])
    await conn.commit()
    now_ms = int(time.time() * 1000)
    return {
        "run": {
            "info": {
                "run_id": run_id,
                "run_uuid": run_id,
                "experiment_id": pid,
                "run_name": run_name or key,
                "status": "RUNNING",
                "start_time": int(body.get("start_time") or now_ms),
                "lifecycle_stage": "active",
            },
            "data": {"metrics": [], "params": [], "tags": body.get("tags") or []},
        }
    }


@router.post("/api/2.0/mlflow/runs/update")
async def mlflow_update_run(request: Request,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    body = await request.json()
    run_id = str(body.get("run_id") or body.get("run_uuid") or "").strip()
    run = await _run(conn, who, run_id)
    status = str(body.get("status") or "FINISHED").upper()
    state = _MLFLOW_STATUS.get(status, "finished")
    await runs_store.upsert(conn, run["project_id"], run["key"], state=state)
    await conn.commit()
    return {
        "run_info": {
            "run_id": run["id"],
            "run_uuid": run["id"],
            "experiment_id": run["project_id"],
            "status": status,
            "end_time": int(body.get("end_time") or time.time() * 1000),
        }
    }


@router.post("/api/2.0/mlflow/runs/log-metric")
async def mlflow_log_metric(request: Request,
                            who: rbac.Principal = Depends(principal),
                            conn: AsyncSession = Depends(db)):
    body = await request.json()
    run_id = str(body.get("run_id") or body.get("run_uuid") or "").strip()
    await _run(conn, who, run_id)
    key = str(body.get("key") or "").strip()
    value = float(body["value"])
    step = float(body.get("step") or 0)
    wall = float(body.get("timestamp") or time.time() * 1000) / 1000.0
    await metrics_store.log_points(conn, run_id, [(key, step, 0, value, wall)])
    await runs_store.touch(conn, run_id)
    await conn.commit()
    return {}


@router.post("/api/2.0/mlflow/runs/log-parameter")
async def mlflow_log_param(request: Request,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    body = await request.json()
    run_id = str(body.get("run_id") or body.get("run_uuid") or "").strip()
    run = await _run(conn, who, run_id)
    cfg = dict(run.get("config") or {})
    cfg[str(body.get("key") or "")] = body.get("value")
    await runs_store.upsert(conn, run["project_id"], run["key"], config=cfg)
    await conn.commit()
    return {}


@router.post("/api/2.0/mlflow/runs/log-batch")
async def mlflow_log_batch(request: Request,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    body = await request.json()
    run_id = str(body.get("run_id") or body.get("run_uuid") or "").strip()
    run = await _run(conn, who, run_id)
    pts = []
    for m in body.get("metrics") or []:
        wall = float(m.get("timestamp") or time.time() * 1000) / 1000.0
        pts.append((str(m["key"]), float(m.get("step") or 0), 0,
                    float(m["value"]), wall))
    if pts:
        await metrics_store.log_points(conn, run_id, pts)
        await runs_store.touch(conn, run_id)
    params = body.get("params") or []
    if params:
        cfg = dict(run.get("config") or {})
        for p in params:
            cfg[str(p["key"])] = p.get("value")
        await runs_store.upsert(conn, run["project_id"], run["key"], config=cfg)
    await conn.commit()
    return {}


def _otlp_attrs(raw_attrs: list[dict] | None) -> dict:
    out: dict = {}
    for item in raw_attrs or []:
        key = str(item.get("key") or "")
        val = item.get("value") or {}
        if not key or not isinstance(val, dict):
            continue
        for kind in ("stringValue", "intValue", "doubleValue", "boolValue"):
            if kind in val:
                out[key] = val[kind]
                break
    return out


@router.post("/v1/traces")
async def otlp_traces(request: Request,
                      project_id: str = "",
                      x_spice_project: str = Header(default=""),
                      who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    pid = (project_id or x_spice_project).strip()
    if not pid:
        raise HTTPException(400, "project_id query param or X-Spice-Project header is required")
    await _project(conn, who, pid, "ingest")
    body = await request.json()
    spans: list[dict] = []
    for res_span in body.get("resourceSpans") or []:
        res_attrs = _otlp_attrs((res_span.get("resource") or {}).get("attributes"))
        for scope_span in res_span.get("scopeSpans") or []:
            for sp in scope_span.get("spans") or []:
                attrs = {**res_attrs, **_otlp_attrs(sp.get("attributes"))}
                start_ns = int(sp.get("startTimeUnixNano") or 0)
                end_ns = int(sp.get("endTimeUnixNano") or 0)
                status_obj = sp.get("status") or {}
                code = str(status_obj.get("code") or "")
                spans.append({
                    "trace_id": sp.get("traceId") or "",
                    "span_id": sp.get("spanId") or "",
                    "parent_id": sp.get("parentSpanId") or "",
                    "name": sp.get("name") or "span",
                    "kind": str(attrs.get("gen_ai.operation.name") or "llm"),
                    "model": str(attrs.get("gen_ai.request.model")
                                 or attrs.get("llm.model_name") or ""),
                    "status": "error" if code in ("2", "STATUS_CODE_ERROR") else "ok",
                    "started_at": start_ns / 1e9 if start_ns else time.time(),
                    "ended_at": end_ns / 1e9 if end_ns else None,
                    "input_tokens": attrs.get("gen_ai.usage.input_tokens", 0),
                    "output_tokens": attrs.get("gen_ai.usage.output_tokens", 0),
                    "attributes": attrs,
                })
    if not spans:
        return {"partialSuccess": {}, "ingested": 0}
    count = await llm_store.ingest(conn, pid, spans)
    await conn.commit()
    return {"partialSuccess": {}, "ingested": count}
