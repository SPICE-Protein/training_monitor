# SPDX-License-Identifier: AGPL-3.0-or-later

"""Run health checks: notice a training run that stopped being healthy.

Training failures are rarely a clean crash. The job is still "running", the
process is still alive, and nothing is being learned: the heartbeat stopped,
the loss went NaN three points ago, or it climbed away from its best value.
The executor only sees session boundaries, so a wedged run looks healthy until
someone opens the dashboard.

This loop closes that gap. Every tick it looks at each project's running runs
and raises at most one finding per kind:

    stalled    no heartbeat for `stale_minutes` (default 30)
    nan        the last `nan_streak` (default 3) loss points are not finite
    diverged   latest loss is `loss_factor` (default 4x) above the run minimum

The metric defaults to the first key containing "loss"; a project can name one
with `health.metric`. Detection is bounded: only the most recent rows of one
series are read, so a two-million-point run costs the same as a short one.

A finding is deduplicated by `(run_id, kind)`. It is raised once, resolves when
the next tick no longer sees it, and alerts again only if it recurs. The
project opts in or out with a config block:

    {"health": {"enabled": true, "stale_minutes": 30, "nan_streak": 3,
                "loss_factor": 4, "min_points": 20, "metric": "train/loss",
                "auto_cancel": ["stalled"]}}

`auto_cancel` is false by default. When it names a kind (or is true), the
active job is canceled, but only if this run is in that job's queue: a
healthy run must not be stopped because a different run in the project looks
bad. A flow with a matching trigger (`run.stalled`, `run.diverged`,
`run.nan`) runs once per finding; its annotations and notifications are
applied, and its decision is recorded but not executed. Without a matching
flow the built-in alert goes to the global channels.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time

from sqlalchemy import select

from ..store import flows as flows_store
from ..store import health as health_store
from ..store import jobs as jobs_store
from ..store import metrics as metrics_store
from ..store import projects as projects_store
from ..store import runs as runs_store
from ..store.db import connect
from ..store.models import Annotation, Metric
from .flow import notify
from .flow.runtime import FlowError, run_graph

log = logging.getLogger("spice_monitor.health")

DEFAULT_INTERVAL = 60.0
DEFAULTS = {
    "stale_minutes": 30.0,
    "nan_streak": 3,
    "loss_factor": 4.0,
    "min_points": 20,
}


def _number(health: dict, name: str, minimum: float) -> float:
    try:
        value = float(health.get(name, DEFAULTS[name]))
    except (TypeError, ValueError):
        value = DEFAULTS[name]
    return max(minimum, value)


def settings(health: dict) -> dict:
    """The project's health block with defaults and sane floors applied."""
    return {
        "stale_minutes": _number(health, "stale_minutes", 1.0),
        "nan_streak": int(_number(health, "nan_streak", 2)),
        "loss_factor": _number(health, "loss_factor", 1.1),
        "min_points": int(_number(health, "min_points", 5)),
    }


def loss_key(keys: list[str], configured: str = "") -> str:
    """The configured metric, else the first loss-like key."""
    configured = (configured or "").strip()
    if configured:
        return configured
    for key in keys:
        if "loss" in key.lower():
            return key
    return ""


def analyze(run: dict, health: dict, values: list[float | None],
            keys: list[str], now: float | None = None) -> dict[str, str]:
    """Findings for one run. `values` are newest-first.

    Pure so the thresholds can be tested without a database or a scheduler.
    """
    options = settings(health)
    now = time.time() if now is None else now
    found: dict[str, str] = {}

    beat = run.get("heartbeat_at") or run.get("updated_at")
    if beat:
        silent = max(0.0, now - float(beat)) / 60.0
        phase = str((run.get("summary") or {}).get("phase") or "").lower()
        stale_limit = options["stale_minutes"]
        if phase in ("compiling", "warming_up"):
            stale_limit = max(
                stale_limit,
                float(health.get("compile_stale_minutes") or 60.0))
        if silent >= stale_limit:
            found["stalled"] = (
                f"no heartbeat for {silent:.0f} min "
                f"(limit {stale_limit:.0f})")

    key = loss_key(keys, str(health.get("metric") or ""))
    if not key or not values:
        return found

    trailing = 0
    for value in values:
        try:
            finite = value is not None and math.isfinite(float(value))
        except (TypeError, ValueError):
            finite = False
        if finite:
            break
        trailing += 1
    if trailing >= options["nan_streak"] and trailing < len(values):
        found["nan"] = f"{key}: the last {trailing} points are not finite"
        return found

    finite_values = []
    for value in values:
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            finite_values.append(number)
    if len(finite_values) >= options["min_points"]:
        latest, best = finite_values[0], min(finite_values)
        if best > 0 and latest > best * options["loss_factor"]:
            found["diverged"] = (
                f"{key} rose from {best:.4g} to {latest:.4g} "
                f"({latest / best:.1f}x, limit {options['loss_factor']:.1f}x)")
    return found


def analyze_telemetry(health: dict, gpu_utils: list[float | None],
                      gpu_mems: list[float | None]) -> dict[str, str]:
    """Detect sustained GPU idle or OOM-risk memory pressure from `sys/gpu*`."""
    found: dict[str, str] = {}
    min_samples = int(_number(health, "telemetry_min_samples", 5)
                      if "telemetry_min_samples" in health else 5)
    idle_pct = float(health.get("gpu_idle_pct", 5.0))
    oom_pct = float(health.get("oom_pct", 98.0))

    utils = [float(v) for v in gpu_utils if v is not None and math.isfinite(float(v))]
    if len(utils) >= min_samples and all(v <= idle_pct for v in utils[:min_samples]):
        avg_u = sum(utils[:min_samples]) / min_samples
        found["gpu_idle"] = (
            f"GPU utilization stayed at {avg_u:.1f}% over last {min_samples} samples "
            f"(threshold {idle_pct:.1f}%)")

    mems = [float(v) for v in gpu_mems if v is not None and math.isfinite(float(v))]
    if len(mems) >= min_samples and all(v >= oom_pct for v in mems[:min_samples]):
        peak = max(mems[:min_samples])
        found["oom_risk"] = (
            f"GPU memory stayed >= {oom_pct:.1f}% (peak {peak:.1f}%) "
            f"over last {min_samples} samples")
    return found


async def _recent_values(conn, run_id: str, key: str,
                         limit: int) -> list[float | None]:
    result = await conn.execute(
        select(Metric.value)
        .where(Metric.run_id == run_id, Metric.key == key)
        .order_by(Metric.step.desc(), Metric.attempt.desc()).limit(limit))
    return list(result.scalars().all())


def _alert_text(project: dict, run: dict, kind: str, detail: str) -> str:
    label = project.get("name") or project.get("slug") or project["id"]
    return (f"[{label}] run {run.get('key')} is unhealthy: "
            f"run.{kind} — {detail}")


def _auto_cancel(health: dict, kind: str) -> bool:
    value = health.get("auto_cancel")
    if value is True:
        return True
    if isinstance(value, str):
        value = [value]
    if isinstance(value, (list, tuple)):
        return kind in value or f"run.{kind}" in value
    return False


async def _apply_flow(conn, project: dict, run: dict, kind: str,
                      detail: str) -> bool:
    """Run the flows whose trigger matches this finding.

    Returns True when at least one flow matched, in which case the flow owns
    the alert: sending the built-in one as well would notify twice.
    """
    trigger_name = f"run.{kind}"
    ctx = {
        "event": trigger_name, "project": project["id"],
        "run": run.get("key"), "tag": run.get("key"),
        "target": run.get("key"),
        "run_id": run["id"], "state": run.get("state"),
        "summary": run.get("summary") or {},
        "health": {"kind": kind, "detail": detail},
    }
    matched = False
    for flow in await flows_store.list_flows(conn, project["id"]):
        doc = await flows_store.doc(conn, flow["id"])
        if not doc:
            continue
        event = next((node.get("data", {}).get("event")
                      for node in doc.get("nodes") or []
                      if node.get("type") == "trigger"), "")
        if event != trigger_name:
            continue
        matched = True
        started = time.time()
        try:
            decision = run_graph(doc, dict(ctx))
        except (FlowError, ValueError) as exc:
            await flows_store.create_run(
                conn, flow["id"], project["id"], trigger_name, ctx,
                {}, "failed", started, time.time(), str(exc)[:2000])
            log.warning("health flow %s failed on %s: %s", flow["id"],
                        run.get("key"), exc)
            continue
        await flows_store.create_run(
            conn, flow["id"], project["id"], trigger_name, ctx, decision,
            "succeeded", started, time.time())
        for text in decision.get("annotations") or []:
            conn.add(Annotation(run_id=run["id"], step=None, kind="flow",
                                text=str(text), created_at=time.time()))
        if decision.get("notifications"):
            targets = await notify.global_channels(conn)
            if targets:
                await notify.deliver(
                    conn, project["id"], run["id"], targets,
                    notify.describe(project.get("name") or project["slug"],
                                    str(run.get("key")), decision),
                    {"project": project["id"], "run": run.get("key"),
                     "health": kind, "detail": detail}, log=log.info)
    return matched


async def _on_open(conn, project: dict, run: dict, health: dict,
                   finding: dict) -> None:
    kind, detail = finding["kind"], finding["detail"]
    text = _alert_text(project, run, kind, detail)
    conn.add(Annotation(run_id=run["id"], step=None, kind="health",
                        text=text, created_at=time.time()))
    handled_by_flow = await _apply_flow(conn, project, run, kind, detail)
    if not handled_by_flow:
        targets = await notify.global_channels(conn)
        if targets:
            await notify.deliver(
                conn, project["id"], run["id"], targets, text,
                {"project": project["id"], "run": run.get("key"),
                 "health": kind, "detail": detail}, log=log.info)
    await health_store.mark_notified(conn, finding["id"])

    if not _auto_cancel(health, kind):
        return
    job = await jobs_store.active(conn, project["id"])
    if job is None:
        return
    queue = (job.get("spec") or {}).get("queue") or []
    if isinstance(queue, str):
        queue = queue.replace(",", " ").split()
    queue = [str(item).lower() for item in queue]
    if str(run.get("key") or "").lower() not in queue:
        return
    await jobs_store.cancel(conn, job["id"], f"health {kind}: {detail}")
    conn.add(Annotation(run_id=run["id"], step=None, kind="health",
                        text=f"job {job['id']} canceled: {kind}",
                        created_at=time.time()))


async def check_run(conn, project: dict, run: dict, health: dict) -> list[str]:
    """Evaluate one running run and return the kinds that are open now."""
    opened = await health_store.open_for(conn, run["id"])
    options = settings(health)
    keys = await metrics_store.keys(conn, run["id"])
    key = loss_key(keys, str(health.get("metric") or ""))
    values = []
    if key and key in keys:
        limit = max(int(options["min_points"]) * 2,
                    int(options["nan_streak"]) * 4, 60)
        values = await _recent_values(conn, run["id"], key, limit)
    found = analyze(run, health, values, keys)
    if health.get("telemetry", True):
        gpu_utils = (await _recent_values(conn, run["id"], "sys/gpu0/util", 20)
                     if "sys/gpu0/util" in keys else [])
        gpu_mems = (await _recent_values(conn, run["id"], "sys/gpu0/mem_pct", 20)
                    if "sys/gpu0/mem_pct" in keys else [])
        if gpu_utils or gpu_mems:
            found.update(analyze_telemetry(health, gpu_utils, gpu_mems))

    for kind, detail in found.items():
        finding, created = await health_store.record(
            conn, project["id"], run["id"], kind, detail)
        if created:
            log.info("run %s (%s): %s", run.get("key"),
                     project.get("slug"), detail)
            await _on_open(conn, project, run, health, finding)
    for kind in opened:
        if kind not in found:
            await health_store.resolve(conn, run["id"], kind)
    return list(found)


async def tick(db_path: str) -> dict:
    """One pass over every project. Returns counts for logging and tests."""
    checked = raised = resolved = 0
    async with connect(db_path) as conn:
        for row in await projects_store.list_all(conn):
            try:
                config = json.loads(row.get("config") or "{}")
            except (TypeError, ValueError):
                config = {}
            health = config.get("health") or {}
            if health.get("enabled") is False:
                continue
            project = {**row, "config": config}
            runs = await runs_store.list_runs(conn, row["id"], limit=1000)
            running = [run for run in runs if run.get("state") == "running"]
            for run in running:
                checked += 1
                opened = await health_store.open_for(conn, run["id"])
                kinds = await check_run(conn, project, run, health)
                raised += len(set(kinds) - set(opened))
                resolved += len(set(opened) - set(kinds))
            # A finished or stopped run cannot still be stalled; leaving the
            # row open would make the project's health lane lie.
            for run in runs:
                if run.get("state") == "running":
                    continue
                for kind in await health_store.open_for(conn, run["id"]):
                    if await health_store.resolve(conn, run["id"], kind):
                        resolved += 1
        await conn.commit()
    return {"checked": checked, "raised": raised, "resolved": resolved}


class HealthScheduler:
    """The task the server runs for the lifetime of the process."""

    def __init__(self, db_path: str, interval: float = DEFAULT_INTERVAL):
        self.db_path = db_path
        self.interval = max(5.0, float(interval))
        if not log.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter(
                "%(asctime)s health %(levelname)s %(message)s"))
            log.addHandler(handler)
            log.setLevel(logging.INFO)
            log.propagate = False

    async def run_forever(self) -> None:
        # One interval before the first pass: a restart must not alert on the
        # gap the restart itself created.
        while True:
            await asyncio.sleep(self.interval)
            try:
                counts = await tick(self.db_path)
                if counts["raised"] or counts["resolved"]:
                    log.info("health pass: %s", counts)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - keep the loop alive
                log.exception("health pass failed")
