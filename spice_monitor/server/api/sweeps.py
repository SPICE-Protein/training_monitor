# SPDX-License-Identifier: AGPL-3.0-or-later

"""Sweep definitions and trials."""
from __future__ import annotations
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...store import jobs as jobs_store, sweeps as sweeps_store
from .schemas import ClaimIn, SweepIn, SweepLaunchIn, SweepTrialIn
from .access import _project, _run_by_name, db, principal
from .jobs import _start_runner

router = APIRouter()

# ------------------------------------------------------------------- sweeps
async def _sweep(conn, who: rbac.Principal, sweep_id: str,
                 need: str = "read") -> dict:
    item = await sweeps_store.get(conn, sweep_id)
    if item is None:
        raise HTTPException(404, "sweep not found")
    await _project(conn, who, item["project_id"], need)
    return item


@router.get("/projects/{pid}/sweeps")
async def project_sweeps(pid: str, who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"sweeps": await sweeps_store.list_sweeps(conn, pid)}


@router.post("/projects/{pid}/sweeps", status_code=201)
async def create_sweep(pid: str, body: SweepIn,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "exec")
    spec = {"method": body.method, "params": body.params, "seed": body.seed,
            "command": body.command}
    if body.budget is not None:
        spec["budget"] = body.budget
    if body.objective is not None:
        spec["objective"] = body.objective
    if body.early_stop is not None:
        spec["early_stop"] = body.early_stop
    if body.pruning is not None:
        spec["pruning"] = body.pruning
    if body.halving is not None:
        spec["halving"] = body.halving
    try:
        item = await sweeps_store.create(conn, pid, body.name, spec,
                                         who.user_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await conn.commit()
    return item


@router.get("/sweeps/{sweep_id}")
async def get_sweep(sweep_id: str, who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    return await _sweep(conn, who, sweep_id)


@router.delete("/sweeps/{sweep_id}")
async def delete_sweep(sweep_id: str,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    await _sweep(conn, who, sweep_id, "manage")
    await sweeps_store.delete(conn, sweep_id)
    await conn.commit()
    return {"ok": True}


@router.post("/sweeps/{sweep_id}/next", status_code=201)
async def next_sweep_trial(sweep_id: str,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    """Grow a bayes sweep by one trial, chosen from its finished results."""
    await _sweep(conn, who, sweep_id, "exec")
    try:
        trial = await sweeps_store.next_point(conn, sweep_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if trial is None:
        raise HTTPException(409, "no untried point left in this sweep")
    await conn.commit()
    return {"trial": trial}


@router.post("/sweeps/{sweep_id}/claim")
async def claim_sweep_trial(sweep_id: str, body: ClaimIn | None = None,
                            who: rbac.Principal = Depends(principal),
                            conn: AsyncSession = Depends(db)):
    await _sweep(conn, who, sweep_id, "exec")
    trial = await sweeps_store.claim(
        conn, sweep_id,
        (body.worker if body else "") or str(who.user_id or ""))
    await conn.commit()
    return {"trial": trial}


@router.post("/sweeps/{sweep_id}/trials/{trial_id}/launch", status_code=201)
async def launch_sweep_trial(sweep_id: str, trial_id: str,
                             body: SweepLaunchIn, request: Request,
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    """Create an exec job from a trial; the runner mirrors its state back."""
    item = await _sweep(conn, who, sweep_id, "exec")
    trial = next((row for row in item["trials"] if row["id"] == trial_id), None)
    if trial is None:
        raise HTTPException(404, "trial not found")
    if trial["state"] in sweeps_store.TERMINAL or trial["state"] == "running":
        raise HTTPException(409, f"trial is {trial['state']}")
    spec = dict(body.spec)
    spec["params"] = trial["params"]
    if trial.get("resource"):
        # A halving trial runs at its rung's budget, not the caller's default.
        spec["max_episodes"] = int(trial["resource"])
    spec["sweep"] = {"sweep_id": sweep_id, "trial_id": trial_id,
                     "index": trial["index_no"]}
    job_id = await jobs_store.create(conn, item["project_id"], spec,
                                     body.flow_id or "")
    await sweeps_store.set_trial(conn, sweep_id, trial_id, "claimed",
                                 job_id=job_id)
    await conn.commit()
    project = await _project(conn, who, item["project_id"], "exec")
    try:
        await _start_runner(request.app, conn, project, job_id)
    except Exception as exc:  # noqa: BLE001 - record why the launch failed
        await sweeps_store.set_trial(conn, sweep_id, trial_id, "failed",
                                     job_id=job_id, note=str(exc)[:2000])
        await jobs_store.set_state(conn, job_id, "failed", str(exc))
        await conn.commit()
        raise HTTPException(400, f"cannot start job: {exc}") from exc
    sweep = await sweeps_store.get(conn, sweep_id) or {"trials": []}
    return {"job": job_id,
            "trial": next(row for row in sweep["trials"]
                          if row["id"] == trial_id)}


@router.post("/sweeps/{sweep_id}/trials/{trial_id}")
async def update_sweep_trial(sweep_id: str, trial_id: str,
                             body: SweepTrialIn,
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    item = await _sweep(conn, who, sweep_id, "exec")
    run_id = (await _run_by_name(conn, item["project_id"], body.run))["id"] \
        if body.run else None
    try:
        trial = await sweeps_store.set_trial(
            conn, sweep_id, trial_id, body.state, run_id=run_id,
            job_id=body.job or None, note=body.note)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if trial is None:
        raise HTTPException(404, "trial not found")
    await conn.commit()
    return {"trial": trial}
