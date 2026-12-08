# SPDX-License-Identifier: AGPL-3.0-or-later

"""Evaluation sets for LLM outputs.

A set is a named list of items: an input, an optional expected answer and
free-form metadata. Running a set calls the project's own command once per
item with `{rubric, set, item}` on stdin and stores the output, score and
comment it returns. The monitor never calls a model itself, so the same
table holds a cloud judge, a local model and a deterministic stand-in used
in CI.

Aggregates are per run: number of items, number scored, mean score and, when
a threshold is given, the share of scores at or above it. A run is a
snapshot: editing a set afterwards does not rewrite old results.
"""
from __future__ import annotations

import json
import time
import uuid

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select, update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import row as as_row, rows as as_rows, select_rows
from .models import LlmEvalItem, LlmEvalResult, LlmEvalRun, LlmEvalSet

MAX_ITEMS = 5000
MAX_ITEMS_PER_RUN = 100
MAX_INPUT = 20000


def _item(row: dict) -> dict:
    try:
        row["meta"] = json.loads(row.get("meta") or "{}")
    except ValueError:
        row["meta"] = {}
    return row


def _clean_items(items) -> list[dict]:
    if not isinstance(items, list) or not items:
        raise ValueError("items must be a non-empty list")
    if len(items) > MAX_ITEMS:
        raise ValueError(f"a set holds at most {MAX_ITEMS} items")
    out = []
    for index, raw in enumerate(items):
        if not isinstance(raw, dict):
            raise ValueError(f"item {index} must be an object")
        text = raw.get("input")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"item {index} needs a non-empty `input`")
        if len(text) > MAX_INPUT:
            raise ValueError(f"item {index} input is longer than {MAX_INPUT} characters")
        expected = raw.get("expected") or ""
        if not isinstance(expected, str):
            raise ValueError(f"item {index} `expected` must be a string")
        meta = raw.get("meta") or {}
        if not isinstance(meta, dict):
            raise ValueError(f"item {index} `meta` must be an object")
        out.append({"input": text, "expected": expected, "meta": meta})
    return out


async def create_set(conn, project_id: str, name: str, items,
                     description: str = "") -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("a set needs a name")
    clean = _clean_items(items)
    taken = (await conn.execute(
        select(LlmEvalSet.id).where(LlmEvalSet.project_id == project_id,
                                    LlmEvalSet.name == name))).first()
    if taken is not None:
        raise ValueError(f"eval set {name!r} already exists")
    now = time.time()
    set_id = uuid.uuid4().hex
    conn.add(LlmEvalSet(id=set_id, project_id=project_id, name=name,
                        description=description[:4000],
                        created_at=now, updated_at=now))
    await conn.flush()
    await conn.execute(sqlite_insert(LlmEvalItem).values([
        {"id": uuid.uuid4().hex, "set_id": set_id, "project_id": project_id,
         "index_no": index, "input": item["input"],
         "expected": item["expected"], "meta": json.dumps(item["meta"]),
         "created_at": now}
        for index, item in enumerate(clean)]))
    return await get_set(conn, set_id) or {}


async def list_sets(conn, project_id: str, limit: int = 200) -> list[dict]:
    latest = select(
        LlmEvalRun.set_id, LlmEvalRun.id.label("run_id"),
        LlmEvalRun.state.label("state"),
        LlmEvalRun.mean_score.label("mean_score"),
        LlmEvalRun.pass_rate.label("pass_rate"),
        LlmEvalRun.created_at.label("created_at"),
        func.row_number().over(
            partition_by=LlmEvalRun.set_id,
            order_by=LlmEvalRun.created_at.desc()).label("rank"),
    ).subquery()
    result = await conn.execute(
        select_rows(LlmEvalSet).where(LlmEvalSet.project_id == project_id)
        .order_by(LlmEvalSet.created_at.desc())
        .limit(max(1, min(limit, 500))))
    sets = as_rows(result)
    counts = dict((await conn.execute(
        select(LlmEvalItem.set_id, func.count())
        .where(LlmEvalItem.project_id == project_id)
        .group_by(LlmEvalItem.set_id))).all())
    runs = {}
    for row in as_rows(await conn.execute(
            select(latest).where(latest.c.rank == 1))):
        runs[row["set_id"]] = row
    for item in sets:
        item["n_items"] = counts.get(item["id"], 0)
        last = runs.get(item["id"])
        item["last_run"] = ({key: value for key, value in last.items()
                             if key not in ("rank", "set_id")}
                            if last else None)
    return sets


async def get_set(conn, set_id: str) -> dict | None:
    item = as_row(await conn.execute(
        select_rows(LlmEvalSet).where(LlmEvalSet.id == set_id)))
    if item is None:
        return None
    item["items"] = [_item(row) for row in as_rows(await conn.execute(
        select_rows(LlmEvalItem).where(LlmEvalItem.set_id == set_id)
        .order_by(LlmEvalItem.index_no)))]
    item["runs"] = await list_runs(conn, set_id)
    return item


async def items_for(conn, set_id: str, limit: int | None = None) -> list[dict]:
    stmt = (select_rows(LlmEvalItem).where(LlmEvalItem.set_id == set_id)
            .order_by(LlmEvalItem.index_no))
    if limit:
        stmt = stmt.limit(int(limit))
    return [_item(row) for row in as_rows(await conn.execute(stmt))]


async def delete_set(conn, set_id: str) -> None:
    run_ids = [row["id"] for row in as_rows(await conn.execute(
        select(LlmEvalRun.id).where(LlmEvalRun.set_id == set_id)))]
    if run_ids:
        await conn.execute(sql_delete(LlmEvalResult).where(
            LlmEvalResult.run_id.in_(run_ids)))
    await conn.execute(sql_delete(LlmEvalRun).where(
        LlmEvalRun.set_id == set_id))
    await conn.execute(sql_delete(LlmEvalItem).where(
        LlmEvalItem.set_id == set_id))
    await conn.execute(sql_delete(LlmEvalSet).where(LlmEvalSet.id == set_id))


async def start_run(conn, project_id: str, set_id: str,
                    threshold: float | None = None) -> dict:
    exists = (await conn.execute(
        select(LlmEvalSet.id).where(LlmEvalSet.id == set_id,
                                    LlmEvalSet.project_id == project_id)))
    if exists.first() is None:
        raise ValueError("eval set not found")
    now = time.time()
    run_id = uuid.uuid4().hex
    conn.add(LlmEvalRun(id=run_id, set_id=set_id, project_id=project_id,
                        state="running", threshold=threshold,
                        created_at=now))
    await conn.flush()
    return {"id": run_id, "set_id": set_id, "project_id": project_id,
            "state": "running", "threshold": threshold, "created_at": now}


async def save_result(conn, run_id: str, item: dict, output: str,
                      score: float | None, comment: str = "",
                      threshold: float | None = None) -> dict:
    passed = None
    if threshold is not None and score is not None:
        passed = 1 if score >= float(threshold) else 0
    result_id = uuid.uuid4().hex
    await conn.execute(sqlite_insert(LlmEvalResult).values(
        id=result_id, run_id=run_id, item_id=item["id"],
        index_no=item["index_no"], output=output[:20000], score=score,
        passed=passed, comment=comment[:4000]))
    return {"id": result_id, "item_id": item["id"],
            "index_no": item["index_no"], "output": output[:20000],
            "score": score, "passed": passed,
            "comment": comment[:4000]}


async def finish_run(conn, run_id: str, *, n_items: int | None = None,
                     error: str = "", state: str = "complete") -> dict:
    rows = as_rows(await conn.execute(
        select_rows(LlmEvalResult).where(LlmEvalResult.run_id == run_id)))
    scores = [row["score"] for row in rows if row["score"] is not None]
    mean = sum(scores) / len(scores) if scores else None
    threshold = (await conn.execute(
        select(LlmEvalRun.threshold).where(
            LlmEvalRun.id == run_id))).scalar_one_or_none()
    rate = None
    if threshold is not None and scores:
        rate = sum(1 for row in rows
                   if row["score"] is not None and row["score"] >= threshold) \
            / len(scores)
    await conn.execute(
        sql_update(LlmEvalRun).where(LlmEvalRun.id == run_id).values(
            state=state, n_items=int(n_items if n_items is not None else len(rows)),
            n_scored=len(scores),
            mean_score=mean, pass_rate=rate, error=error[:2000],
            ended_at=time.time()))
    return await get_run(conn, run_id) or {}


async def list_runs(conn, set_id: str, limit: int = 50) -> list[dict]:
    result = await conn.execute(
        select_rows(LlmEvalRun).where(LlmEvalRun.set_id == set_id)
        .order_by(LlmEvalRun.created_at.desc())
        .limit(max(1, min(limit, 200))))
    return as_rows(result)


async def get_run(conn, run_id: str, with_results: bool = True) -> dict | None:
    item = as_row(await conn.execute(
        select_rows(LlmEvalRun).where(LlmEvalRun.id == run_id)))
    if item is None:
        return None
    if with_results:
        item["results"] = as_rows(await conn.execute(
            select_rows(LlmEvalResult).where(LlmEvalResult.run_id == run_id)
            .order_by(LlmEvalResult.index_no)))
    return item


def slice_breakdown(eval_run: dict, items_by_id: dict[str, dict] | None = None,
                    slice_key: str = "slice") -> dict[str, dict]:
    """Group eval results by item metadata slice and compute mean score & pass rate."""
    buckets: dict[str, list[dict]] = {}
    for res in eval_run.get("results") or []:
        meta = {}
        if items_by_id and res.get("item_id") in items_by_id:
            meta = items_by_id[res["item_id"]].get("metadata") or {}
        label = str(meta.get(slice_key) or "default")
        buckets.setdefault(label, []).append(res)
    out: dict[str, dict] = {}
    for label, rows in sorted(buckets.items()):
        scores = [float(r["score"]) for r in rows if r.get("score") is not None]
        passed = sum(1 for r in rows if r.get("passed"))
        out[label] = {
            "count": len(rows),
            "n_scored": len(scores),
            "mean_score": round(sum(scores) / len(scores), 4) if scores else None,
            "pass_rate": round(passed / len(rows), 4) if rows else None,
        }
    return out