# SPDX-License-Identifier: AGPL-3.0-or-later

"""Reports: a titled panel layout plus a frozen data snapshot.

Publishing takes the snapshot once, so a link sent to a collaborator keeps
showing the numbers that were reviewed even after the runs have moved on.
Unpublishing revokes the link immediately.

Share tokens use the same shape as API tokens and are stored as sha256.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
import uuid

from sqlalchemy import delete as sql_delete
from sqlalchemy import select, update as sql_update

from .db import row as as_row, rows as as_rows, select_rows
from .models import Report

PREFIX = "rep"


def _decode(item: dict | None) -> dict | None:
    if item is None:
        return None
    try:
        item["doc"] = json.loads(item.get("doc") or "{}")
    except ValueError:
        item["doc"] = {}
    item.pop("share_hash", None)
    item["published"] = bool(item.get("share_prefix"))
    return item


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


async def list_reports(conn, project_id: str, limit: int = 200) -> list[dict]:
    result = await conn.execute(
        select_rows(Report).where(Report.project_id == project_id)
        .order_by(Report.updated_at.desc()).limit(max(1, min(limit, 500))))
    return [_decode(item) or {} for item in as_rows(result)]


async def get(conn, report_id: str) -> dict | None:
    return _decode(as_row(await conn.execute(
        select_rows(Report).where(Report.id == report_id))))


async def create(conn, project_id: str, name: str, doc: dict, *,
                 title: str = "", created_by: str | None = None) -> dict:
    report_id = uuid.uuid4().hex
    now = time.time()
    conn.add(Report(id=report_id, project_id=project_id,
                    name=name.strip() or "report", title=title,
                    doc=json.dumps(doc), version=1, created_by=created_by,
                    created_at=now, updated_at=now))
    await conn.flush()
    return await get(conn, report_id) or {}


async def update(conn, report_id: str, *, name: str | None = None,
                 title: str | None = None, doc: dict | None = None) -> dict:
    values: dict = {"updated_at": time.time(), "version": Report.version + 1}
    if name is not None:
        values["name"] = name.strip() or "report"
    if title is not None:
        values["title"] = title
    if doc is not None:
        values["doc"] = json.dumps(doc)
    await conn.execute(sql_update(Report).where(Report.id == report_id)
                       .values(**values))
    return await get(conn, report_id) or {}


async def publish(conn, report_id: str,
                  expires_days: float | None = None) -> str:
    """Create or replace the share token. Returns it; only the hash is kept."""
    secret = secrets.token_urlsafe(24)
    token = f"{PREFIX}_{secret[:8]}_{secret}"
    now = time.time()
    expires = now + expires_days * 86400 if expires_days else None
    await conn.execute(sql_update(Report).where(Report.id == report_id).values(
        share_hash=_hash(token), share_prefix=token[:len(PREFIX) + 9],
        share_created_at=now, share_expires_at=expires, updated_at=now))
    return token


async def unpublish(conn, report_id: str) -> None:
    await conn.execute(sql_update(Report).where(Report.id == report_id).values(
        share_hash=None, share_prefix=None, share_created_at=None,
        share_expires_at=None, updated_at=time.time()))


async def by_token(conn, token: str) -> dict | None:
    item = as_row(await conn.execute(
        select_rows(Report).where(Report.share_hash == _hash(token))))
    if item is None:
        return None
    expires = item["share_expires_at"]
    if expires is not None and expires < time.time():
        return None
    return _decode(item)


async def snapshot(conn, project_id: str, run_ids: list[str],
                   panels: list[dict], max_points: int = 400) -> dict:
    """Collect what the report's panels read, once, at publish time.

    Only the runs, metrics, tables and media the layout names are copied.
    A report that plots two curves does not drag the whole project along.
    """
    from . import media, metrics, runs as runs_store
    from .models import Run, RunTable

    wanted = [run_id for run_id in run_ids if run_id]
    if wanted:
        found = as_rows(await conn.execute(
            select_rows(Run).where(Run.project_id == project_id,
                                   Run.id.in_(wanted))))
        order = {run_id: index for index, run_id in enumerate(wanted)}
        found = sorted(found, key=lambda item: order.get(item["id"], len(order)))
    else:
        found = as_rows(await conn.execute(
            select_rows(Run).where(Run.project_id == project_id)
            .order_by(Run.updated_at.desc()).limit(8)))

    metric_keys: set[str] = set()
    table_kinds: set[str] = set()
    media_keys: set[str] = set()
    for panel in panels:
        config = panel.get("config") or {}
        kind = panel.get("panel")
        if kind in ("line", "overlay", "parallel"):
            metric_keys.update(k for k in (config.get("keys") or []) if k)
        if kind == "scatter":
            metric_keys.update(k for k in (config.get("x"), config.get("y")) if k)
        if kind in ("bar", "histogram") and config.get("key"):
            metric_keys.add(config["key"])
        if kind in ("table", "heatmap") and config.get("kind"):
            table_kinds.add(config["kind"])
        if kind == "media":
            media_keys.add(str(config.get("key") or "figure"))

    runs_out = []
    for item in found:
        run_id = item["id"]
        keys = sorted(metric_keys) or (await metrics.keys(conn, run_id))[:4]
        series = await metrics.series_map(conn, run_id, keys, max_points)
        # Panels stored as tables keep their first rows; 500 is a report, not
        # an export, and the page shows the cap.
        tables = {}
        for kind in table_kinds:
            table = as_row(await conn.execute(
                select(RunTable.header, RunTable.rows).where(
                    RunTable.run_id == run_id, RunTable.kind == kind)))
            if table is None:
                continue
            try:
                header = json.loads(table["header"] or "[]")
                body = json.loads(table["rows"] or "[]")
            except ValueError:
                continue
            tables[kind] = {"header": header, "rows": body[:500]}
        figures = {}
        for key in media_keys:
            figures[key] = [
                {field: entry[field] for field in
                 ("id", "key", "step", "mime", "size", "sha256", "created_at")}
                for entry in await media.latest(conn, run_id, key, limit=12)
            ]
        run = await runs_store.get(conn, run_id) or {}
        runs_out.append({
            "id": run_id, "key": item["key"], "name": item["name"],
            "state": item["state"], "color": item["color"],
            "summary": run.get("summary") or {},
            "series": series, "tables": tables, "media": figures,
        })
    return {"runs": runs_out, "metric_keys": sorted(metric_keys),
            "tables": sorted(table_kinds), "media": sorted(media_keys),
            "max_points": max_points}


async def delete(conn, report_id: str) -> None:
    await conn.execute(sql_delete(Report).where(Report.id == report_id))