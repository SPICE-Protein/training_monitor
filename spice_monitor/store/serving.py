# SPDX-License-Identifier: AGPL-3.0-or-later

"""Store helpers for model deployments and production drift monitoring."""
from __future__ import annotations

import json
import math
import time
import uuid

from sqlalchemy import delete as sql_delete
from sqlalchemy import update

from .db import row as as_row, rows as as_rows, select_rows
from .models import Deployment, DriftCheck

BACKENDS = ("docker_http", "vllm", "tgi", "triton", "external")
STATUSES = ("active", "canary", "drifted", "stopped", "failed")


def _decode(item: dict | None) -> dict | None:
    if item is None:
        return None
    try:
        item["config"] = json.loads(item.get("config") or "{}")
    except ValueError:
        item["config"] = {}
    return item


def compute_psi(expected: list[float], actual: list[float],
                bins: int = 10) -> float:
    """Population Stability Index between baseline and live sample values."""
    exp = [float(x) for x in expected if math.isfinite(float(x))]
    act = [float(x) for x in actual if math.isfinite(float(x))]
    if not exp or not act:
        return 0.0
    lo = min(min(exp), min(act))
    hi = max(max(exp), max(act))
    if hi <= lo:
        return 0.0
    bins = max(2, min(bins, 50))
    width = (hi - lo) / bins
    exp_counts = [0] * bins
    act_counts = [0] * bins
    for val in exp:
        idx = min(bins - 1, max(0, int((val - lo) / width)))
        exp_counts[idx] += 1
    for val in act:
        idx = min(bins - 1, max(0, int((val - lo) / width)))
        act_counts[idx] += 1
    eps = 1e-4
    psi = 0.0
    for ec, ac in zip(exp_counts, act_counts):
        ep = max(eps, ec / len(exp))
        ap = max(eps, ac / len(act))
        psi += (ap - ep) * math.log(ap / ep)
    return round(psi, 6)


async def create_deployment(conn, project_id: str, artifact_id: str,
                            name: str, *, backend: str = "docker_http",
                            endpoint_url: str = "", status: str = "active",
                            traffic_weight: int = 100,
                            config: dict | None = None,
                            created_by: str | None = None) -> dict:
    dep_id = uuid.uuid4().hex
    now = time.time()
    conn.add(Deployment(
        id=dep_id,
        project_id=project_id,
        artifact_id=artifact_id,
        name=name.strip(),
        backend=backend if backend in BACKENDS else "docker_http",
        endpoint_url=endpoint_url.strip(),
        status=status if status in STATUSES else "active",
        traffic_weight=max(0, min(100, int(traffic_weight))),
        config=json.dumps(config or {}),
        created_by=created_by,
        created_at=now,
        updated_at=now,
    ))
    await conn.flush()
    return await get_deployment(conn, dep_id) or {}


async def get_deployment(conn, deployment_id: str) -> dict | None:
    return _decode(as_row(await conn.execute(
        select_rows(Deployment).where(Deployment.id == deployment_id))))


async def list_deployments(conn, project_id: str, limit: int = 100) -> list[dict]:
    items = as_rows(await conn.execute(
        select_rows(Deployment).where(Deployment.project_id == project_id)
        .order_by(Deployment.updated_at.desc()).limit(limit)))
    return [_decode(item) for item in items if item is not None]


async def update_deployment(conn, deployment_id: str, **fields) -> dict | None:
    patch: dict = {"updated_at": time.time()}
    if "artifact_id" in fields and fields["artifact_id"]:
        patch["artifact_id"] = str(fields["artifact_id"])
    if "endpoint_url" in fields and fields["endpoint_url"] is not None:
        patch["endpoint_url"] = str(fields["endpoint_url"]).strip()
    if "status" in fields and fields["status"] in STATUSES:
        patch["status"] = fields["status"]
    if "traffic_weight" in fields and fields["traffic_weight"] is not None:
        patch["traffic_weight"] = max(0, min(100, int(fields["traffic_weight"])))
    if "config" in fields and isinstance(fields["config"], dict):
        patch["config"] = json.dumps(fields["config"])
    await conn.execute(
        update(Deployment).where(Deployment.id == deployment_id).values(**patch))
    await conn.flush()
    return await get_deployment(conn, deployment_id)


async def delete_deployment(conn, deployment_id: str) -> None:
    await conn.execute(
        sql_delete(DriftCheck).where(DriftCheck.deployment_id == deployment_id))
    await conn.execute(
        sql_delete(Deployment).where(Deployment.id == deployment_id))


async def record_drift(conn, deployment_id: str, project_id: str, *,
                       metric: str = "psi", score: float,
                       threshold: float = 0.2, detail: str = "") -> dict:
    check_id = uuid.uuid4().hex
    now = time.time()
    status = "drifted" if float(score) >= float(threshold) else "ok"
    conn.add(DriftCheck(
        id=check_id,
        deployment_id=deployment_id,
        project_id=project_id,
        metric=metric,
        score=float(score),
        threshold=float(threshold),
        status=status,
        detail=detail,
        checked_at=now,
    ))
    if status == "drifted":
        await conn.execute(
            update(Deployment).where(Deployment.id == deployment_id)
            .values(status="drifted", updated_at=now))
    await conn.flush()
    return as_row(await conn.execute(
        select_rows(DriftCheck).where(DriftCheck.id == check_id))) or {}


async def list_drifts(conn, deployment_id: str, limit: int = 100) -> list[dict]:
    return as_rows(await conn.execute(
        select_rows(DriftCheck).where(DriftCheck.deployment_id == deployment_id)
        .order_by(DriftCheck.checked_at.desc()).limit(limit)))
