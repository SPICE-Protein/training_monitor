# SPDX-License-Identifier: AGPL-3.0-or-later

"""Advancing, pruning and handing out trials."""
from __future__ import annotations

import json
import math
import statistics
import time
import uuid

from sqlalchemy import select, update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..db import row as as_row, rows as as_rows, select_rows
from ..models import Sweep, SweepTrial
from .records import get
from .rows import _trial
from .spec import ACTIVE, MAX_TRIALS, TERMINAL, TRIAL_STATES
from .state import _maybe_stop, _refresh_state, _scored, _sweep_row

async def _advance(conn, sweep_id: str) -> int:
    """Promote the survivors of a finished rung to a larger resource.

    Successive halving, bounded to the declared rounds. A rung only advances
    once every trial on it is terminal, so a slow session holds the whole
    rung rather than being skipped. Returns how many trials were added.
    """
    from ..models import Run

    item = await _sweep_row(conn, sweep_id)
    if item is None or item["state"] in ("closed", "stopped"):
        return 0
    spec = item["spec"] or {}
    halving = spec.get("halving")
    metric = (spec.get("objective") or {}).get("metric")
    if not halving or not metric:
        return 0
    trials = [_trial(found) for found in as_rows(await conn.execute(
        select_rows(SweepTrial).where(SweepTrial.sweep_id == sweep_id)
        .order_by(SweepTrial.index_no)))]
    if not trials:
        return 0
    rung = max(trial["rung"] for trial in trials)
    current = [trial for trial in trials if trial["rung"] == rung]
    if not current or any(trial["state"] in ACTIVE for trial in current):
        return 0
    if rung + 1 >= int(halving.get("rounds") or 1):
        return 0
    values = {}
    for found in as_rows(await conn.execute(
            select(SweepTrial.id, Run.summary)
            .select_from(Run.__table__.join(
                SweepTrial.__table__, SweepTrial.run_id == Run.id))
            .where(SweepTrial.sweep_id == sweep_id,
                   SweepTrial.rung == rung,
                   SweepTrial.state == "complete"))):
        try:
            value = (json.loads(found["summary"] or "{}") or {}).get(metric)
        except ValueError:
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool) \
                and math.isfinite(float(value)):
            values[found["id"]] = float(value)
    scored = [trial for trial in current if trial["id"] in values]
    if not scored:
        return 0
    goal = (spec.get("objective") or {}).get("goal") or "min"
    scored.sort(key=lambda trial: values[trial["id"]], reverse=goal == "max")
    keep = max(1, math.ceil(len(scored) / int(halving.get("factor") or 2)))
    keep = min(keep, MAX_TRIALS - len(trials))
    if keep < 1:
        return 0
    resource = int(halving.get("start_resource") or 1) * \
        int(halving.get("scale") or 2) ** (rung + 1)
    now = time.time()
    start = max(trial["index_no"] for trial in trials) + 1
    await conn.execute(sqlite_insert(SweepTrial).values([
        {"id": uuid.uuid4().hex, "sweep_id": sweep_id,
         "index_no": start + offset,
         "params": json.dumps(trial["params"]), "state": "pending",
         "rung": rung + 1, "resource": resource,
         "created_at": now, "updated_at": now}
        for offset, trial in enumerate(scored[:keep])]))
    await _refresh_state(conn, sweep_id)
    return keep


async def maybe_prune_run(conn, run_id: str) -> dict | None:
    """Cancel a running trial whose live objective trails the median.

    Called on every heartbeat for the run a trial is bound to. A trial is
    eligible once at least `min_trials` trials have finished with a score;
    its live value then has to stay worse than their median by more than
    `min_delta`. The bound executor job is canceled with the same note, so
    the runner stops the remote session the next time it polls.
    """
    from .. import jobs as jobs_store
    from .. import runs as runs_store

    trial = as_row(await conn.execute(
        select_rows(SweepTrial).where(
            SweepTrial.run_id == run_id,
            SweepTrial.state.in_(("claimed", "running")))))
    if trial is None:
        return None
    item = await _sweep_row(conn, trial["sweep_id"])
    if item is None or item["state"] != "open":
        return None
    spec = item["spec"] or {}
    rule, objective = spec.get("pruning"), spec.get("objective") or {}
    metric = objective.get("metric")
    if not rule or not metric:
        return None
    run = await runs_store.get(conn, run_id)
    live = ((run or {}).get("summary") or {}).get(metric)
    if isinstance(live, bool) or not isinstance(live, (int, float)) \
            or not math.isfinite(float(live)):
        return None
    values = await _scored(conn, trial["sweep_id"], metric)
    if len(values) < int(rule.get("min_trials") or 2):
        return None
    median = float(statistics.median(values))
    goal = objective.get("goal") or "min"
    delta = float(rule.get("min_delta") or 0)
    worse = live > median + delta if goal == "min" else live < median - delta
    if not worse:
        return None
    side = "above" if goal == "min" else "below"
    reason = (f"pruned: {metric} {float(live):g} is {side} the median "
              f"{median:g} of {len(values)} finished trials")
    now = time.time()
    canceled = await conn.execute(
        sql_update(SweepTrial)
        .where(SweepTrial.id == trial["id"],
               SweepTrial.state.in_(("claimed", "running")))
        .values(state="canceled", note=reason[:2000], updated_at=now))
    if not canceled.rowcount:
        return None
    if trial.get("job_id"):
        await jobs_store.cancel(conn, trial["job_id"], reason)
    await _refresh_state(conn, trial["sweep_id"])
    await _advance(conn, trial["sweep_id"])
    return {"trial_id": trial["id"], "sweep_id": trial["sweep_id"],
            "state": "canceled", "note": reason}


async def next_point(conn, sweep_id: str) -> dict | None:
    """Add one trial to a `bayes` sweep, chosen from its finished trials.

    The objective is read from each finished trial's bound run summary. A
    completed trial without that metric is history with no value and is
    ignored. Returns None when the budget is spent or every point is tried.
    """
    from ...exec import bayes
    from .. import runs as runs_store

    item = await get(conn, sweep_id)
    if item is None:
        raise ValueError("sweep not found")
    if item["method"] != "bayes":
        raise ValueError("only a bayes sweep computes its next trial")
    if item["state"] == "stopped":
        return None
    spec = item["spec"] or {}
    objective = spec.get("objective") or {}
    metric = objective.get("metric")
    trials = item["trials"]
    if len(trials) >= int(spec.get("budget") or MAX_TRIALS):
        return None
    history = []
    for trial in trials:
        if trial["state"] != "complete" or not trial.get("run_id"):
            continue
        run = await runs_store.get(conn, trial["run_id"])
        summary = (run or {}).get("summary") or {}
        value = summary.get(metric)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            history.append({"params": trial["params"], "value": float(value)})
    picks = bayes.pick(
        spec["params"], history, 1,
        int(spec.get("seed") or 0) + len(trials),
        objective.get("goal") or "min",
        avoid=[trial["params"] for trial in trials])
    if not picks:
        return None
    now = time.time()
    index = max((trial["index_no"] for trial in trials), default=-1) + 1
    trial_id = uuid.uuid4().hex
    await conn.execute(sqlite_insert(SweepTrial).values(
        id=trial_id, sweep_id=sweep_id, index_no=index,
        params=json.dumps(picks[0]), state="pending",
        created_at=now, updated_at=now))
    await _refresh_state(conn, sweep_id)
    found = as_row(await conn.execute(
        select_rows(SweepTrial).where(SweepTrial.id == trial_id)))
    return _trial(found) if found else None


async def claim(conn, sweep_id: str, worker: str = "") -> dict | None:
    """Hand the lowest pending trial to a worker, exactly once."""
    for _ in range(8):
        trial_id = (await conn.execute(
            select(SweepTrial.id).where(
                SweepTrial.sweep_id == sweep_id,
                SweepTrial.state == "pending")
            .order_by(SweepTrial.index_no).limit(1))).scalar_one_or_none()
        if trial_id is None:
            return None
        now = time.time()
        taken = await conn.execute(
            sql_update(SweepTrial)
            .where(SweepTrial.id == trial_id, SweepTrial.state == "pending")
            .values(state="claimed", claimed_by=worker[:120], updated_at=now))
        if taken.rowcount:
            await _refresh_state(conn, sweep_id)
            claimed = as_row(await conn.execute(
                select_rows(SweepTrial).where(SweepTrial.id == trial_id)))
            return _trial(claimed) if claimed else None
    return None


async def set_trial(conn, sweep_id: str, trial_id: str, state: str,
                    run_id: str | None = None, note: str | None = None,
                    job_id: str | None = None) -> dict | None:
    if state not in TRIAL_STATES:
        raise ValueError(f"state must be one of {', '.join(TRIAL_STATES)}")
    current = as_row(await conn.execute(
        select_rows(SweepTrial).where(SweepTrial.id == trial_id,
                                      SweepTrial.sweep_id == sweep_id)))
    if current is None:
        return None
    if current["state"] in TERMINAL and state != "pending":
        raise ValueError(
            f"trial is already {current['state']}; reopen it to pending first")
    values: dict = {"state": state, "updated_at": time.time()}
    if run_id is not None:
        values["run_id"] = run_id or None
    if job_id is not None:
        values["job_id"] = job_id or None
    if note is not None:
        values["note"] = note[:2000]
    if state == "pending":
        values["claimed_by"] = ""
    await conn.execute(sql_update(SweepTrial).where(SweepTrial.id == trial_id)
                       .values(**values))
    if state == "pending":
        # Reopening a trial is an explicit request to continue, so it also
        # lifts an earlier stop.
        await conn.execute(sql_update(Sweep).where(Sweep.id == sweep_id)
                           .values(state="open", updated_at=time.time()))
    if state in TERMINAL:
        await _maybe_stop(conn, sweep_id)
        await _advance(conn, sweep_id)
    await _refresh_state(conn, sweep_id)
    updated = as_row(await conn.execute(
        select_rows(SweepTrial).where(SweepTrial.id == trial_id)))
    return _trial(updated) if updated else None
