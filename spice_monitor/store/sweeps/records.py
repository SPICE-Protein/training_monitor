# SPDX-License-Identifier: AGPL-3.0-or-later

"""Creating, reading and deleting sweeps."""
from __future__ import annotations

import json
import time
import uuid

from sqlalchemy import delete as sql_delete, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..db import row as as_row, rows as as_rows, select_rows
from ..models import Sweep, SweepTrial
from .rows import _counts, _row, _trial
from .spec import expand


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


async def delete(conn, sweep_id: str) -> None:
    await conn.execute(sql_delete(SweepTrial).where(
        SweepTrial.sweep_id == sweep_id))
    await conn.execute(sql_delete(Sweep).where(Sweep.id == sweep_id))
