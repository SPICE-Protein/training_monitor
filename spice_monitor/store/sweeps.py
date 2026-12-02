# SPDX-License-Identifier: AGPL-3.0-or-later

"""Parameter sweeps, expanded once into a queue of trials.

A sweep is a declared search space plus a method. Creation expands it into
concrete rows; from then on every trial has a stable index and is claimed,
run and finished without recomputing the space. Because the expansion is
deterministic for both methods (grid by mixed-radix order, random by a
seeded sample), two people creating the same sweep get the same trial list.

The store does not run anything. Claiming a trial is the hand-off point for
the executor, a shell script or a person; the state machine is the same.
"""
from __future__ import annotations

import json
import math
import random
import statistics
import time
import uuid

from sqlalchemy import delete as sql_delete
from sqlalchemy import select, update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import row as as_row, rows as as_rows, select_rows
from .models import Sweep, SweepTrial

MAX_TRIALS = 500
MAX_PARAMS = 20
MAX_VALUES = 500
METHODS = ("grid", "random", "bayes", "optuna", "ray", "external")
EXTERNAL = {"optuna", "ray", "external"}
TRIAL_STATES = ("pending", "claimed", "running", "complete", "failed", "canceled")
TERMINAL = {"complete", "failed", "canceled"}
ACTIVE = {"pending", "claimed", "running"}


def _scalar(value, name: str):
    if isinstance(value, (dict, list, tuple)) or value is None:
        raise ValueError(f"parameter {name!r} must hold scalar values")
    if not isinstance(value, (str, int, float, bool)):
        raise ValueError(f"parameter {name!r} holds {type(value).__name__}")
    return value


def _normalise(spec: dict) -> dict:
    if not isinstance(spec, dict):
        raise ValueError("spec must be an object")
    method = str(spec.get("method") or "grid").lower()
    if method not in METHODS:
        raise ValueError(f"method must be one of {', '.join(METHODS)}")
    raw = spec.get("params")
    if not isinstance(raw, dict) or not raw:
        raise ValueError("params must map names to lists of values")
    if len(raw) > MAX_PARAMS:
        raise ValueError(f"a sweep has at most {MAX_PARAMS} parameters")
    params = {}
    for name in sorted(raw):
        values = raw[name] if isinstance(raw[name], list) else [raw[name]]
        if not values:
            raise ValueError(f"parameter {name!r} has no values")
        if len(values) > MAX_VALUES:
            raise ValueError(f"parameter {name!r} has more than {MAX_VALUES} values")
        clean = []
        for value in values:
            scalar = _scalar(value, name)
            if scalar not in clean:
                clean.append(scalar)
        params[str(name)] = clean
    total = math.prod(len(values) for values in params.values())
    command = str(spec.get("command") or "").strip()
    if method in EXTERNAL and not command:
        raise ValueError(f"{method} needs a suggester command")
    budget = spec.get("budget")
    if budget in (None, ""):
        if method == "grid" and total > MAX_TRIALS:
            raise ValueError(
                f"grid expands to {total} trials; give a budget of at most {MAX_TRIALS}")
        budget = min(total, MAX_TRIALS) if method not in EXTERNAL else min(20, MAX_TRIALS)
    try:
        budget = int(budget)
    except (TypeError, ValueError) as exc:
        raise ValueError("budget must be an integer") from exc
    if budget < 1 or budget > MAX_TRIALS:
        raise ValueError(f"budget must be between 1 and {MAX_TRIALS}")
    seed = spec.get("seed", 0)
    try:
        seed = int(seed or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("seed must be an integer") from exc
    objective = spec.get("objective")
    wanted = None
    if isinstance(objective, str) and objective.strip():
        wanted = {"metric": objective.strip(), "goal": "min"}
    elif isinstance(objective, dict) and str(objective.get("metric") or "").strip():
        goal = str(objective.get("goal") or "min").lower()
        wanted = {"metric": str(objective["metric"]).strip(),
                  "goal": goal if goal in ("min", "max") else "min"}
    if method == "bayes" and wanted is None:
        raise ValueError("a bayes sweep needs an objective metric")
    stop = _early_stop(spec.get("early_stop"), wanted)
    prune = _pruning(spec.get("pruning"), wanted)
    halving = _halving(spec.get("halving"), wanted, method)
    if halving and (stop or prune):
        # Both of those compare one objective across every finished trial;
        # a halving sweep's rungs have different budgets, so a comparison
        # across them points the wrong way.
        raise ValueError("choose halving or early_stop/pruning, not both")
    clean = {"method": method, "params": params, "budget": budget,
             "seed": seed, "count": total}
    if wanted:
        clean["objective"] = wanted
    if stop:
        clean["early_stop"] = stop
    if prune:
        clean["pruning"] = prune
    if halving:
        clean["halving"] = halving
    if command:
        clean["command"] = command
    return clean


def _early_stop(raw, objective: dict | None) -> dict | None:
    """Validate the optional stop rule: patience in scored trials and a target."""
    if raw in (None, {}, False):
        return None
    if not isinstance(raw, dict):
        raise ValueError("early_stop must be an object")
    if objective is None:
        raise ValueError("early_stop needs an objective metric to watch")
    try:
        patience = int(raw.get("patience", 5))
    except (TypeError, ValueError) as exc:
        raise ValueError("early_stop.patience must be an integer") from exc
    if not 1 <= patience <= 50:
        raise ValueError("early_stop.patience must be between 1 and 50")
    try:
        delta = float(raw.get("min_delta", 0.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("early_stop.min_delta must be a number") from exc
    if not math.isfinite(delta) or delta < 0:
        raise ValueError("early_stop.min_delta must be a finite, non-negative number")
    clean = {"patience": patience, "min_delta": delta}
    if raw.get("target") not in (None, ""):
        try:
            target = float(raw["target"])
        except (TypeError, ValueError) as exc:
            raise ValueError("early_stop.target must be a number") from exc
        if not math.isfinite(target):
            raise ValueError("early_stop.target must be finite")
        clean["target"] = target
    return clean


def _pruning(raw, objective: dict | None) -> dict | None:
    """Validate the optional live-pruning rule (median pruner)."""
    if raw in (None, {}, False):
        return None
    if not isinstance(raw, dict):
        raise ValueError("pruning must be an object")
    if objective is None:
        raise ValueError("pruning needs an objective metric to compare")
    try:
        min_trials = int(raw.get("min_trials", 2))
    except (TypeError, ValueError) as exc:
        raise ValueError("pruning.min_trials must be an integer") from exc
    if not 1 <= min_trials <= 50:
        raise ValueError("pruning.min_trials must be between 1 and 50")
    try:
        delta = float(raw.get("min_delta", 0.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("pruning.min_delta must be a number") from exc
    if not math.isfinite(delta) or delta < 0:
        raise ValueError("pruning.min_delta must be a finite, non-negative number")
    return {"min_trials": min_trials, "min_delta": delta}


def _halving(raw, objective: dict | None, method: str) -> dict | None:
    """Validate the optional successive-halving scheduler."""
    if raw in (None, {}, False):
        return None
    if not isinstance(raw, dict):
        raise ValueError("halving must be an object")
    if objective is None:
        raise ValueError("halving needs an objective metric")
    if method == "bayes":
        raise ValueError("halving does not combine with bayes; use early_stop")

    def whole(name: str, default: int, low: int, high: int) -> int:
        try:
            value = int(raw.get(name, default))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"halving.{name} must be an integer") from exc
        if not low <= value <= high:
            raise ValueError(f"halving.{name} must be between {low} and {high}")
        return value

    factor = whole("factor", 3, 2, 10)
    return {"factor": factor, "rounds": whole("rounds", 3, 1, 8),
            "start_resource": whole("start_resource", 5, 1, 1_000_000),
            "scale": whole("scale", factor, 2, 10)}


def _decode(index: int, params: dict) -> dict:
    """Mixed-radix index to one combination, first parameter slowest."""
    out, rest = {}, index
    for name, values in params.items():
        rest, digit = divmod(rest, len(values))
        out[name] = values[digit]
    return out


def expand(spec: dict, history: list[dict] | None = None) -> tuple[dict, list[dict]]:
    """Normalised spec and the trial list it stands for."""
    from ..exec import suggest

    clean = _normalise(spec)
    params, budget = clean["params"], clean["budget"]
    total = clean["count"]
    if clean["method"] in EXTERNAL:
        combos = suggest.external(clean["command"], params, history or [],
                                  budget, clean["seed"])
        return clean, combos
    if clean["method"] == "grid":
        indices = list(range(min(budget, total)))
    else:
        # A bayes sweep starts from a few random points and grows one trial
        # at a time through `next_point`, so its budget is the final size.
        size = budget if clean["method"] != "bayes" else min(5, budget)
        rng = random.Random(clean["seed"])
        indices = rng.sample(range(total), min(size, total))
    return clean, [_decode(index, params) for index in indices]


def _row(item: dict | None) -> dict | None:
    if item is None:
        return None
    try:
        item["spec"] = json.loads(item.get("spec") or "{}")
    except ValueError:
        item["spec"] = {}
    return item


def _trial(item: dict) -> dict:
    try:
        item["params"] = json.loads(item.get("params") or "{}")
    except ValueError:
        item["params"] = {}
    return item


async def create(conn, project_id: str, name: str, spec: dict,
                 created_by: str | None = None) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("a sweep needs a name")
    taken = (await conn.execute(
        select(Sweep.id).where(Sweep.project_id == project_id,
                               Sweep.name == name))).first()
    if taken is not None:
        raise ValueError(f"sweep {name!r} already exists")
    clean, combos = expand(spec)
    now = time.time()
    sweep_id = uuid.uuid4().hex
    conn.add(Sweep(id=sweep_id, project_id=project_id, name=name,
                   method=clean["method"], spec=json.dumps(clean), state="open",
                   created_by=created_by, created_at=now, updated_at=now))
    await conn.flush()
    if combos:
        halving = clean.get("halving")
        await conn.execute(sqlite_insert(SweepTrial).values([
            {"id": uuid.uuid4().hex, "sweep_id": sweep_id, "index_no": index,
             "params": json.dumps(combo), "state": "pending", "rung": 0,
             "resource": (int(halving["start_resource"]) if halving else None),
             "created_at": now, "updated_at": now}
            for index, combo in enumerate(combos)]))
    return await get(conn, sweep_id) or {}


async def get(conn, sweep_id: str) -> dict | None:
    out = _row(as_row(await conn.execute(
        select_rows(Sweep).where(Sweep.id == sweep_id))))
    if out is None:
        return None
    out["trials"] = [_trial(item) for item in as_rows(await conn.execute(
        select_rows(SweepTrial).where(SweepTrial.sweep_id == sweep_id)
        .order_by(SweepTrial.index_no)))]
    out["counts"] = _counts(out["trials"])
    return out


async def get_by_name(conn, project_id: str, name: str) -> dict | None:
    sweep_id = (await conn.execute(
        select(Sweep.id).where(Sweep.project_id == project_id,
                               Sweep.name == name))).scalar_one_or_none()
    return await get(conn, sweep_id) if sweep_id else None


def _counts(trials: list[dict]) -> dict:
    counts = {state: 0 for state in TRIAL_STATES}
    for trial in trials:
        counts[trial["state"]] = counts.get(trial["state"], 0) + 1
    counts["total"] = len(trials)
    return counts


async def list_sweeps(conn, project_id: str, limit: int = 200) -> list[dict]:
    result = await conn.execute(
        select_rows(Sweep).where(Sweep.project_id == project_id)
        .order_by(Sweep.created_at.desc()).limit(max(1, min(limit, 500))))
    out = []
    for item in as_rows(result):
        item = _row(item) or {}
        item["counts"] = _counts([_trial(t) for t in as_rows(await conn.execute(
            select_rows(SweepTrial).where(
                SweepTrial.sweep_id == item["id"])))])
        out.append(item)
    return out


async def _refresh_state(conn, sweep_id: str) -> None:
    states = list((await conn.execute(
        select(SweepTrial.state).where(SweepTrial.sweep_id == sweep_id)
    )).scalars().all())
    current = (await conn.execute(
        select(Sweep.state).where(Sweep.id == sweep_id))).scalar_one_or_none()
    state = "open" if any(item in ACTIVE for item in states) else "closed"
    # A stopped sweep stays stopped until someone explicitly reopens a trial.
    if current == "stopped":
        state = "stopped"
    await conn.execute(sql_update(Sweep).where(Sweep.id == sweep_id)
                       .values(state=state, updated_at=time.time()))


async def _scored(conn, sweep_id: str, metric: str) -> list[float]:
    """Objective values of finished trials, in trial order.

    One join reads every bound run summary; the metric is picked in Python
    because summaries are free-form JSON, and a heartbeat must not cost one
    query per trial.
    """
    from .models import Run

    result = await conn.execute(
        select(Run.summary)
        .select_from(Run.__table__.join(
            SweepTrial.__table__, SweepTrial.run_id == Run.id))
        .where(SweepTrial.sweep_id == sweep_id,
               SweepTrial.state == "complete")
        .order_by(SweepTrial.index_no))
    values = []
    for (raw,) in result.all():
        try:
            value = (json.loads(raw or "{}") or {}).get(metric)
        except ValueError:
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool) \
                and math.isfinite(float(value)):
            values.append(float(value))
    return values


async def _sweep_row(conn, sweep_id: str) -> dict | None:
    found = as_row(await conn.execute(
        select(Sweep.state, Sweep.spec).where(Sweep.id == sweep_id)))
    if found is None:
        return None
    try:
        found["spec"] = json.loads(found.get("spec") or "{}")
    except ValueError:
        found["spec"] = {}
    return found


async def _maybe_stop(conn, sweep_id: str) -> bool:
    """Close a sweep whose scored trials stalled or hit the target."""
    item = await _sweep_row(conn, sweep_id)
    if item is None or item["state"] in ("closed", "stopped"):
        return False
    spec = item["spec"] or {}
    stop = spec.get("early_stop")
    objective = spec.get("objective") or {}
    if not stop or not objective.get("metric"):
        return False
    goal = objective.get("goal") or "min"
    values = await _scored(conn, sweep_id, objective["metric"])
    if not values:
        return False
    best, stale, reason = None, 0, ""
    target = stop.get("target")
    for value in values:
        gain = None if best is None else (value - best if goal == "max"
                                          else best - value)
        if best is None or (gain > 0 and gain >= float(stop.get("min_delta", 0))):
            best, stale = value, 0
        else:
            stale += 1
        if stale >= int(stop.get("patience") or 5):
            reason = f"no improvement over {stale} scored trials"
            break
    if not reason and target is not None and best is not None:
        hit = best >= float(target) if goal == "max" else best <= float(target)
        if hit:
            reason = f"target {target:g} reached"
    if not reason:
        return False
    now = time.time()
    await conn.execute(sql_update(SweepTrial).where(
        SweepTrial.sweep_id == sweep_id, SweepTrial.state == "pending")
        .values(state="canceled", note=f"canceled by early stop: {reason}",
                updated_at=now))
    await conn.execute(sql_update(Sweep).where(Sweep.id == sweep_id)
                       .values(state="stopped", updated_at=now))
    return True


async def _advance(conn, sweep_id: str) -> int:
    """Promote the survivors of a finished rung to a larger resource.

    Successive halving, bounded to the declared rounds. A rung only advances
    once every trial on it is terminal, so a slow session holds the whole
    rung rather than being skipped. Returns how many trials were added.
    """
    from .models import Run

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
    from . import jobs as jobs_store
    from . import runs as runs_store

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
    from ..exec import bayes
    from . import runs as runs_store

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


async def delete(conn, sweep_id: str) -> None:
    await conn.execute(sql_delete(SweepTrial).where(
        SweepTrial.sweep_id == sweep_id))
    await conn.execute(sql_delete(Sweep).where(Sweep.id == sweep_id))
