# SPDX-License-Identifier: AGPL-3.0-or-later

"""Auto-refill: keep a declared queue moving without a person.

The executor already decides what happens after each session: continue the
same run, retry it, or move to the next one. What it cannot do is start
itself, so a project that should train unattended needs one more loop. This
module owns that loop.

A project opts in with a `refill` block in its config:

    {"refill": {"enabled": true,
                "targets": ["run-a", "run-b"],
                "max_steps": 20,
                "max_hours": 10.5}}

`targets` is optional; `queue` still works as its older name. Without either
the project's unfinished runs are used in creation order, which is how a
watched source discovers them. A run counts as finished when its summary
says complete, its step count reached the refill target, or its state is
`done`.

The scheduler starts a job only when the project has no queued or running
job and the previous one ended `done` (or there is none). A job that failed,
was stopped or was canceled is a decision for a person; retrying it on a
timer would hide the reason and, for a remote kernel, could submit a second
session beside the one that is still running.
"""
from __future__ import annotations

import asyncio
import json
import logging

from ..store import jobs as jobs_store
from ..store import projects as projects_store
from ..store import runs as runs_store
from ..store.db import connect

log = logging.getLogger("spice_monitor.refill")

DEFAULT_INTERVAL = 60.0
DEFAULT_MAX_STEPS = 40
DEFAULT_MAX_EPISODES = DEFAULT_MAX_STEPS
DEFAULT_MAX_HOURS = 10.5


def decode_config(raw) -> dict:
    try:
        return json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}


def tags(values) -> list[str]:
    """A queue may be a list or a comma/space separated string."""
    if isinstance(values, str):
        values = values.replace(",", " ").split()
    out: list[str] = []
    for value in values or []:
        tag = str(value).strip().lower()
        if tag and tag not in out:
            out.append(tag)
    return out


def is_complete(run: dict | None, max_steps: int) -> bool:
    if run is None:
        return False
    summary = run.get("summary") or {}
    if isinstance(summary, str):
        try:
            summary = json.loads(summary)
        except ValueError:
            summary = {}
    steps = summary.get("steps")
    if steps is None:
        steps = summary.get("episodes")
    try:
        steps = int(steps or 0)
    except (TypeError, ValueError):
        steps = 0
    if steps >= int(max_steps):
        return True
    if summary.get("complete") is True:
        return True
    return run.get("state") == "done"


async def pending(conn, project: dict, refill: dict,
                  blacklist: set[str] | None = None) -> list[str]:
    """Queue order minus runs that are finished and tags a flow blacklisted."""
    max_steps = int(refill.get("max_steps") or refill.get("max_episodes")
                    or DEFAULT_MAX_STEPS)
    queue = tags(refill.get("targets") or refill.get("queue"))
    if not queue:
        runs = await runs_store.list_runs(conn, project["id"], limit=1000)
        runs.sort(key=lambda item: (item.get("created_at") or 0,
                                    item.get("key") or ""))
        queue = [str(item.get("key") or "").lower() for item in runs]
    skipped = blacklist or set()
    kept: list[str] = []
    for tag in queue:
        if not tag or tag in skipped:
            continue
        run = await runs_store.by_key(conn, project["id"], tag)
        if is_complete(run, max_steps):
            continue
        kept.append(tag)
    return kept


def _spec(project: dict, refill: dict, queue: list[str],
          blacklist: set[str]) -> dict:
    spec = {
        "targets": queue,
        "max_steps": int(refill.get("max_steps")
                         or refill.get("max_episodes")
                         or DEFAULT_MAX_STEPS),
        "max_hours": float(refill.get("max_hours")
                           or ((project.get("config") or {}).get("exec") or {})
                           .get("max_hours") or DEFAULT_MAX_HOURS),
        "refill": True,
    }
    if blacklist:
        spec["blacklist"] = sorted(blacklist)
    if refill.get("overrides"):
        spec["overrides"] = refill["overrides"]
    return spec


async def tick(db_path: str, starter) -> list[str]:
    """One pass over every opted-in project. Returns the job ids started.

    `starter(conn, project, spec)` creates the row and launches its runner;
    the server passes its own function so this module stays out of HTTP.
    """
    started: list[str] = []
    async with connect(db_path) as conn:
        for row in await projects_store.list_all(conn):
            config = decode_config(row.get("config"))
            refill = config.get("refill") or {}
            if not refill.get("enabled"):
                continue
            # A watch-only project has nothing to start a session on. Its
            # refill block can stay in the config for when an adapter is set.
            if (not config.get("placements")
                    and (config.get("adapter") or "none").lower()
                    in ("", "none")):
                continue
            project = {**row, "config": config}
            if await jobs_store.active(conn, project["id"]):
                continue
            last = await jobs_store.latest(conn, project["id"])
            if last is not None and last.get("state") != "done":
                continue
            blacklist = set(tags((last or {}).get("spec", {}).get("blacklist")))
            queue = await pending(conn, project, refill, blacklist)
            if not queue:
                continue
            try:
                job_id = await starter(conn, project, _spec(
                    project, refill, queue, blacklist))
            except Exception:  # noqa: BLE001 - one project must not stop others
                log.exception("refill could not start a job for %s",
                              project.get("slug"))
                continue
            log.info("refill started %s for %s: %s", job_id,
                     project.get("slug"), ", ".join(queue))
            started.append(job_id)
    return started


class RefillScheduler:
    """The task the server runs for the lifetime of the process."""

    def __init__(self, db_path: str, starter,
                 interval: float = DEFAULT_INTERVAL):
        self.db_path = db_path
        self.starter = starter
        self.interval = max(5.0, float(interval))
        # The service does not configure root logging, so give this loop its
        # own stderr handler; otherwise a job start would be invisible in the
        # journal.
        if not log.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter(
                "%(asctime)s refill %(levelname)s %(message)s"))
            log.addHandler(handler)
            log.setLevel(logging.INFO)
            log.propagate = False

    async def run_forever(self) -> None:
        # Wait one interval before the first pass: a restart that is itself
        # resuming a running job should not race that resume with a new job.
        while True:
            await asyncio.sleep(self.interval)
            try:
                await tick(self.db_path, self.starter)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - keep the loop alive
                log.exception("refill pass failed")