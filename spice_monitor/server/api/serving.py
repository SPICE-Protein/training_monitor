# SPDX-License-Identifier: AGPL-3.0-or-later

"""Model serving deployments and production drift endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import rbac
from ...exec.flow import notify
from ...store import artifacts as artifacts_store
from ...store import serving as serving_store
from .access import _project, db, principal

router = APIRouter()


class DeploymentIn(BaseModel):
    artifact_id: str
    name: str
    backend: str = "docker_http"
    endpoint_url: str = ""
    status: str = "active"
    traffic_weight: int = 100
    config: dict = Field(default_factory=dict)


class DeploymentPatch(BaseModel):
    artifact_id: str | None = None
    endpoint_url: str | None = None
    status: str | None = None
    traffic_weight: int | None = None
    config: dict | None = None


class DriftIn(BaseModel):
    metric: str = "psi"
    score: float | None = None
    expected: list[float] = Field(default_factory=list)
    actual: list[float] = Field(default_factory=list)
    threshold: float = 0.2
    detail: str = ""


async def _deployment(conn: AsyncSession, who: rbac.Principal,
                      dep_id: str, scope: str = "read") -> dict:
    dep = await serving_store.get_deployment(conn, dep_id)
    if dep is None:
        raise HTTPException(status_code=404, detail="deployment not found")
    await _project(conn, who, dep["project_id"], scope)
    return dep


@router.get("/projects/{pid}/deployments")
async def list_deployments(pid: str, who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "read")
    return {"deployments": await serving_store.list_deployments(conn, pid)}


@router.post("/projects/{pid}/deployments", status_code=201)
async def create_deployment(pid: str, body: DeploymentIn,
                            who: rbac.Principal = Depends(principal),
                            conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    art = await artifacts_store.get(conn, body.artifact_id)
    if art is None or art["project_id"] != pid:
        raise HTTPException(status_code=404, detail="artifact not found")
    dep = await serving_store.create_deployment(
        conn, pid, body.artifact_id, body.name,
        backend=body.backend, endpoint_url=body.endpoint_url,
        status=body.status, traffic_weight=body.traffic_weight,
        config=body.config, created_by=who.user_id)
    await conn.commit()
    return dep


@router.patch("/deployments/{dep_id}")
async def patch_deployment(dep_id: str, body: DeploymentPatch,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    await _deployment(conn, who, dep_id, "write")
    dep = await serving_store.update_deployment(
        conn, dep_id, **body.model_dump(exclude_none=True))
    await conn.commit()
    return dep


@router.delete("/deployments/{dep_id}", status_code=204)
async def delete_deployment(dep_id: str,
                            who: rbac.Principal = Depends(principal),
                            conn: AsyncSession = Depends(db)):
    await _deployment(conn, who, dep_id, "write")
    await serving_store.delete_deployment(conn, dep_id)
    await conn.commit()


@router.post("/deployments/{dep_id}/drift", status_code=201)
async def check_drift(dep_id: str, body: DriftIn,
                      who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    dep = await _deployment(conn, who, dep_id, "ingest")
    score = (body.score if body.score is not None
             else serving_store.compute_psi(body.expected, body.actual))
    check = await serving_store.record_drift(
        conn, dep_id, dep["project_id"], metric=body.metric,
        score=score, threshold=body.threshold, detail=body.detail)
    if check.get("status") == "drifted":
        targets = await notify.global_channels(conn)
        if targets:
            await notify.deliver(
                conn, dep["project_id"], None, targets,
                f"Deployment {dep['name']} drifted ({body.metric}={score:.4f} >= {body.threshold})",
                {"deployment": dep_id, "metric": body.metric, "score": score})
    await conn.commit()
    return check


@router.get("/deployments/{dep_id}/drifts")
async def list_drifts(dep_id: str, who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    await _deployment(conn, who, dep_id, "read")
    return {"drifts": await serving_store.list_drifts(conn, dep_id)}
