# SPDX-License-Identifier: AGPL-3.0-or-later

"""Reading a sweep's state and the scores its finished trials produced."""
from __future__ import annotations

import json
import math
import time

from sqlalchemy import select, update as sql_update

from ..db import row as as_row, rows as as_rows, select_rows
from ..models import Sweep, SweepTrial
from .spec import ACTIVE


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
    from ..models import Run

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
