# SPDX-License-Identifier: AGPL-3.0-or-later

"""Admission control: concurrency, rate and retry backoff.

Placement chooses where a session runs; policy decides whether it may start
now. A project configures the limits under `config.policy`; the executor
consults it before pushing a session and a retry sleeps for the returned
delay. The numbers come from the database, so a restart does not reset the
hourly or daily count.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import time

from sqlalchemy import func, select

from ..store.models import ExecJob, Run, RunSession

TERMINAL_JOB_STATES = ("done", "failed", "stopped", "canceled")


@dataclass
class Policy:
    max_concurrent: int = 1
    max_sessions_per_hour: int | None = None
    max_sessions_per_day: int | None = None
    backoff_base_s: float = 60.0
    backoff_max_s: float = 3600.0
    max_failures: int = 3
    extra: dict = field(default_factory=dict)


def load(config: dict) -> Policy:
    raw = (config or {}).get("policy") or {}
    def _int(name, default):
        try:
            return int(raw.get(name, default))
        except (TypeError, ValueError):
            return default
    def _float(name, default):
        try:
            return float(raw.get(name, default))
        except (TypeError, ValueError):
            return default
    return Policy(
        max_concurrent=max(1, _int("max_concurrent", 1)),
        max_sessions_per_hour=(None if raw.get("max_sessions_per_hour") in (None, "")
                               else max(1, _int("max_sessions_per_hour", 0))),
        max_sessions_per_day=(None if raw.get("max_sessions_per_day") in (None, "")
                              else max(1, _int("max_sessions_per_day", 0))),
        backoff_base_s=max(0.0, _float("backoff_base_s", 60.0)),
        backoff_max_s=max(0.0, _float("backoff_max_s", 3600.0)),
        max_failures=max(1, _int("max_failures", 3)),
        extra=dict(raw),
    )


def backoff_seconds(failures: int, policy: Policy) -> float:
    """Exponential, capped. Zero failures means no wait."""
    if failures <= 0:
        return 0.0
    return min(policy.backoff_max_s, policy.backoff_base_s * (2 ** (failures - 1)))


async def _count(conn, stmt) -> int:
    return int((await conn.execute(stmt)).scalar() or 0)


def _sessions_since(project_id: str, since: float):
    return (select(func.count()).select_from(RunSession)
            .join(Run, Run.id == RunSession.run_id)
            .where(Run.project_id == project_id,
                   RunSession.started_at >= since))


async def state(conn, project_id: str, policy: Policy, now: float | None = None,
                exclude_job: str = "") -> dict:
    now = time.time() if now is None else now
    active = await _count(conn, (
        select(func.count()).select_from(ExecJob)
        .where(ExecJob.project_id == project_id,
               ExecJob.state.in_(("queued", "running")),
               ExecJob.id != exclude_job)))
    hour = await _count(conn, _sessions_since(project_id, now - 3600))
    day = await _count(conn, _sessions_since(project_id, now - 86400))
    return {"active": active, "sessions_last_hour": hour,
            "sessions_last_day": day, "max_concurrent": policy.max_concurrent,
            "max_sessions_per_hour": policy.max_sessions_per_hour,
            "max_sessions_per_day": policy.max_sessions_per_day}


async def admit(conn, project_id: str, policy: Policy,
                now: float | None = None,
                exclude_job: str = "") -> tuple[bool, str, float]:
    """(allowed, reason, retry_after_seconds).

    `exclude_job` is the job asking. A runner has already marked itself
    running when it asks, and it should not count against its own limit.
    """
    now = time.time() if now is None else now
    current = await state(conn, project_id, policy, now, exclude_job)
    if current["active"] >= policy.max_concurrent:
        return False, "concurrency limit reached", 0.0
    if (policy.max_sessions_per_hour is not None
            and current["sessions_last_hour"] >= policy.max_sessions_per_hour):
        return False, "hourly session quota reached", 0.0
    if (policy.max_sessions_per_day is not None
            and current["sessions_last_day"] >= policy.max_sessions_per_day):
        return False, "daily session quota reached", 0.0
    return True, "", 0.0