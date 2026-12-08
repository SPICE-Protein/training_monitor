# SPDX-License-Identifier: AGPL-3.0-or-later

"""LLM spans, traces, judges and evaluation sets."""
from __future__ import annotations
import asyncio
import math
import time
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...store import evals as evals_store, llm as llm_store
from .schemas import EvalRunIn, EvalSetIn, JudgeIn, LlmIngestIn, LlmScoreIn
from .access import _project, _run_by_name, db, principal

router = APIRouter()

# --------------------------------------------------------------------- llm
@router.post("/projects/{pid}/llm/spans", status_code=201)
async def ingest_llm_spans(pid: str, body: LlmIngestIn,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "ingest")
    run_id = (await _run_by_name(conn, pid, body.run))["id"] if body.run else None
    try:
        count = await llm_store.ingest(conn, pid, body.spans, run_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await conn.commit()
    return {"spans": count}


@router.get("/projects/{pid}/llm/traces")
async def llm_traces(pid: str, limit: int = 100,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"traces": await llm_store.traces(conn, pid, limit)}


@router.get("/projects/{pid}/llm/traces/{trace_id}")
async def llm_trace(pid: str, trace_id: str,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    item = await llm_store.trace(conn, pid, trace_id)
    if item is None:
        raise HTTPException(404, "trace not found")
    return item


@router.post("/projects/{pid}/llm/traces/{trace_id}/scores", status_code=201)
async def llm_score(pid: str, trace_id: str, body: LlmScoreIn,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    try:
        item = await llm_store.score(conn, pid, trace_id, body.score,
                                     body.span_id, body.comment, who.user_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    await conn.commit()
    return item


@router.post("/projects/{pid}/llm/traces/{trace_id}/judge", status_code=201)
async def llm_judge(pid: str, trace_id: str, body: JudgeIn | None = None,
                    who: rbac.Principal = Depends(principal),
                    conn: AsyncSession = Depends(db)):
    """Score a trace with the project's own judge command.

    The command is configured once on the project, so no model credential
    lives in the monitor and a CI job can use a deterministic stand-in.
    """
    from ...exec import judge

    project = await _project(conn, who, pid, "write")
    config = project.get("config") or {}
    spec = config.get("judge") or {}
    command = str(spec.get("command") or "").strip()
    if not command:
        raise HTTPException(
            400, "project has no judge command; set config.judge.command")
    detail = await llm_store.trace(conn, pid, trace_id)
    if detail is None:
        raise HTTPException(404, "trace not found")
    spans = detail["spans"]
    span_id = (body.span_id if body else "") or ""
    if span_id:
        spans = [span for span in spans if span["span_id"] == span_id]
        if not spans:
            raise HTTPException(404, "span not found in this trace")
    timeout = max(1.0, min(float(spec.get("timeout_s") or 60), 600.0))
    payload = {"rubric": str(spec.get("rubric") or ""),
               "trace_id": trace_id, "spans": spans}
    try:
        verdicts = await asyncio.to_thread(judge.run, command, payload, timeout)
    except judge.JudgeError as exc:
        raise HTTPException(400, str(exc)) from exc
    saved = []
    for verdict in verdicts:
        target = span_id or verdict["span_id"]
        try:
            saved.append(await llm_store.score(
                conn, pid, trace_id, verdict["score"], target,
                verdict["comment"], who.user_id))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    await conn.commit()
    return {"scores": saved}


# ------------------------------------------------------------ eval sets
async def _eval_set(conn, who: rbac.Principal, set_id: str,
                    need: str = "read") -> dict:
    item = await evals_store.get_set(conn, set_id)
    if item is None:
        raise HTTPException(404, "eval set not found")
    await _project(conn, who, item["project_id"], need)
    return item


@router.post("/projects/{pid}/llm/eval-sets", status_code=201)
async def create_eval_set(pid: str, body: EvalSetIn,
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    """Create a named set. Items are fixed at creation; runs snapshot them."""
    await _project(conn, who, pid, "write")
    try:
        item = await evals_store.create_set(conn, pid, body.name, body.items,
                                            body.description)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await conn.commit()
    return item


@router.get("/projects/{pid}/llm/eval-sets")
async def list_eval_sets(pid: str, who: rbac.Principal = Depends(principal),
                         conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"sets": await evals_store.list_sets(conn, pid)}


@router.get("/llm/eval-sets/{set_id}")
async def get_eval_set(set_id: str, who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    return await _eval_set(conn, who, set_id)


@router.delete("/llm/eval-sets/{set_id}", status_code=204)
async def delete_eval_set(set_id: str,
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    item = await _eval_set(conn, who, set_id, "manage")
    await evals_store.delete_set(conn, item["id"])
    await conn.commit()


@router.post("/llm/eval-sets/{set_id}/runs", status_code=201)
async def run_eval_set(set_id: str, body: EvalRunIn,
                       who: rbac.Principal = Depends(principal),
                       conn: AsyncSession = Depends(db)):
    """Score up to `limit` items with the project's eval command.

    The command is `config.eval.command`; it receives `{rubric, set, item}`
    on stdin. Items are judged one at a time and each result is committed
    with the run, so a long set leaves a partial run rather than nothing.
    """
    from ...exec import evalrun

    item = await _eval_set(conn, who, set_id, "write")
    project = await _project(conn, who, item["project_id"], "write")
    spec = (project.get("config") or {}).get("eval") or {}
    command = str(spec.get("command") or "").strip()
    if not command:
        raise HTTPException(
            400, "project has no eval command; set config.eval.command")
    rubric = str(spec.get("rubric") or "")
    try:
        timeout = max(1.0, min(float(spec.get("timeout_s") or 60), 600.0))
        threshold = None if body.threshold is None else float(body.threshold)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, f"bad eval config: {exc}") from exc
    if threshold is not None and not math.isfinite(threshold):
        raise HTTPException(400, "threshold must be a finite number")
    limit = max(1, min(int(body.limit or 50), evals_store.MAX_ITEMS_PER_RUN))
    entries = await evals_store.items_for(conn, set_id, limit)
    run = await evals_store.start_run(conn, item["project_id"], set_id,
                                      threshold)
    await conn.commit()
    deadline = time.monotonic() + min(600.0, max(60.0, timeout * len(entries)))
    error, failures = "", 0
    try:
        for entry in entries:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                error = "time budget exhausted before every item was scored"
                break
            payload = {"rubric": rubric, "set": item["name"],
                       "item": {"index": entry["index_no"],
                                "input": entry["input"],
                                "expected": entry["expected"],
                                "meta": entry["meta"]}}
            try:
                verdict = await asyncio.to_thread(
                    evalrun.judge, command, payload, min(timeout, remaining))
            except evalrun.JudgeError as exc:
                failures += 1
                await evals_store.save_result(
                    conn, run["id"], entry, "", None,
                    f"error: {exc}", threshold)
                await conn.commit()
                if failures >= 3:
                    error = f"stopped after {failures} failed items: {exc}"
                    break
                continue
            failures = 0
            await evals_store.save_result(
                conn, run["id"], entry, verdict["output"], verdict["score"],
                verdict["comment"], threshold)
            await conn.commit()
    finally:
        done = await evals_store.finish_run(
            conn, run["id"], error=error,
            state="failed" if error else "complete")
        await conn.commit()
    return done


@router.get("/llm/eval-runs/{run_id}/slices")
async def eval_run_slices(run_id: str, slice_key: str = "slice",
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    run = await evals_store.get_run(conn, run_id, with_results=True)
    if run is None:
        raise HTTPException(404, "eval run not found")
    await _project(conn, who, run["project_id"])
    items = await evals_store.items_for(conn, run["set_id"])
    by_id = {it["id"]: it for it in items}
    return {"run_id": run_id, "slice_key": slice_key,
            "slices": evals_store.slice_breakdown(run, by_id, slice_key)}
