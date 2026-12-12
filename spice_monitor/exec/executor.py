# SPDX-License-Identifier: AGPL-3.0-or-later

"""The refill loop, driven by a flow instead of hardcoded policy.

One target at a time. Each session: prepare state, push the job, poll until
it is terminal, collect its output, then ask the project's flow what to do
next. The flow only returns a decision; applying it is the executor's job,
and an invalid or crashing flow falls back to "keep going".

What a target, a budget and a collected output mean is the profile driver's
job. This module owns the part every pipeline shares: admission, retries,
the session row, notifications and the decision loop.

The loop is a coroutine. Pushing, polling and collecting are subprocess or
SSH work, so each call runs on a worker thread while the loop keeps its
place; the database work happens between those calls on the event loop.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
import uuid

from sqlalchemy import select, update as sql_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..adapters.base import ACTIVE, TERMINAL, AdapterError
from ..store import jobs as jobs_store
from ..store import runs as runs_store
from ..store import sweeps as sweeps_store
from ..store.db import connect
from ..store.models import Annotation, Flow, RunSession
from . import policy as exec_policy
from .drivers import SessionDriver, make, spec_blacklist
from .flow import notify
from .flow.defaults import default_for
from .flow.runtime import FlowError, run_graph


def _held_target(held: dict) -> str:
    """The target a saved session marker belongs to.

    `target` is the current key; `protein` is its SPICE-era name.
    """
    return str(held.get("target") or held.get("protein") or "").lower()


class JobRunner:
    """Runs one exec_jobs row to completion. Await `run()`."""

    def __init__(self, db_path: str, project_id: str, job_id: str,
                 adapter, state_store, config: dict, flows: dict[str, dict],
                 poll_s: int = 120, max_sessions: int = 20,
                 logger=print, project_label: str = "", profile: str = "",
                 driver: SessionDriver | None = None):
        self.db_path = db_path
        self.project_id = project_id
        self.project_label = project_label or project_id
        self.job_id = job_id
        self.adapter = adapter
        self.state_store = state_store
        self.config = config
        self.flows = flows
        self.poll_s = poll_s
        self.max_sessions = max_sessions
        self.log = logger
        self.profile = profile or str((config or {}).get("profile") or "")
        self.spec = {}
        self.policy = exec_policy.load(config)
        self.trial_run_id = ""
        self.trial_closed = False
        if driver is None:
            from ..profiles import registry as profiles
            kind = profiles.get(self.profile).driver
            driver = make(kind, db_path=db_path, project_id=project_id,
                          config=config, spec=self.spec,
                          state_store=state_store, adapter=adapter,
                          logger=logger)
        self.driver = driver

    # ------------------------------------------------------------- plumbing
    async def _load_spec(self) -> dict:
        async with connect(self.db_path) as conn:
            return await jobs_store.spec(conn, self.job_id)

    async def _save_spec(self) -> None:
        async with connect(self.db_path) as conn:
            await jobs_store.save_spec(conn, self.job_id, self.spec)
            await conn.commit()

    async def _set_job(self, state: str, error: str = "") -> None:
        async with connect(self.db_path) as conn:
            await jobs_store.set_state(conn, self.job_id, state, error)
            await conn.commit()
        if state in ("done", "failed", "stopped", "canceled"):
            await self._trial({"done": "complete", "failed": "failed",
                               "stopped": "canceled",
                               "canceled": "canceled"}[state])

    async def _trial(self, state: str) -> None:
        """Mirror this job's life onto the sweep trial that launched it."""
        link = self.spec.get("sweep") or {}
        sweep_id, trial_id = link.get("sweep_id"), link.get("trial_id")
        if not (sweep_id and trial_id) or self.trial_closed:
            return
        async with connect(self.db_path) as conn:
            try:
                await sweeps_store.set_trial(
                    conn, sweep_id, trial_id, state,
                    run_id=self.trial_run_id or None, job_id=self.job_id)
                await conn.commit()
                if state in sweeps_store.TERMINAL:
                    self.trial_closed = True
            except ValueError:
                # Already terminal (a manual close raced the runner). The run
                # is still recorded; the sweep keeps the first finished state.
                pass

    async def _session_row(self, run_id: str, state: str,
                           external: str = "") -> str:
        sid = uuid.uuid4().hex
        async with connect(self.db_path) as conn:
            await conn.execute(sqlite_insert(RunSession).values(
                id=sid, run_id=run_id, adapter=self.adapter.name,
                external_id=external, state=state, started_at=time.time()))
            await conn.commit()
        return sid

    async def _end_session(self, sid: str, state: str, hours: float,
                           note: str) -> None:
        async with connect(self.db_path) as conn:
            await conn.execute(sql_update(RunSession).where(
                RunSession.id == sid).values(
                state=state, ended_at=time.time(), gpu_hours=hours,
                session_state=note))
            await conn.commit()

    async def _run_id(self, key: str) -> str:
        async with connect(self.db_path) as conn:
            run = await runs_store.by_key(conn, self.project_id, key)
            if run:
                self.trial_run_id = run["id"]
                return run["id"]
            rid = await runs_store.upsert(
                conn, self.project_id, key, name=key.upper(),
                adapter=self.adapter.name)
            await conn.commit()
            self.trial_run_id = rid
            return rid

    # ----------------------------------------------------------------- run
    async def run(self) -> None:
        self.spec = await self._load_spec()
        self.driver.spec = self.spec
        await self._set_job("running")
        await self._trial("running")
        queue = self.driver.targets(self.spec)
        blacklist = spec_blacklist(self.spec)
        # A session recorded by a runner that stopped is adopted, not pushed
        # again: the remote kernel may still be alive, and a second push would
        # spend a second slot on work the first one is already doing.
        held = self.spec.get("session")
        if not isinstance(held, dict):
            held = {}
        try:
            for target in queue:
                if target in blacklist:
                    self.log(f"{target} is blacklisted; skipping")
                    continue
                budget = self.driver.budget(self.spec, target)
                if (_held_target(held) != target
                        and await self.driver.already_done(target, budget)):
                    self.log(f"{target} already reached {budget} "
                             f"{self.driver.unit}; skipping")
                    continue
                self.spec["current"] = target
                await self._save_spec()
                failures = 0
                first = 1
                if _held_target(held) == target:
                    failures = int(held.get("failures") or 0)
                    first = max(1, int(held.get("attempt") or 1))
                for attempt in range(first, self.max_sessions + 1):
                    if (_held_target(held) == target
                            and int(held.get("attempt") or 0) == attempt):
                        decision = await self._resume_session(
                            target, budget, attempt, held)
                        held = {}
                    else:
                        decision = await self._session(target, budget,
                                                       attempt, failures)
                    if await self._job_state() == "canceled":
                        # A prune or a manual cancel stops the whole job,
                        # not just the session it landed on.
                        await self._set_job("canceled")
                        return
                    kind = decision.get("decision")
                    if decision.get("patch"):
                        self.spec.update(decision["patch"])
                        await self._save_spec()
                    for tag in decision.get("blacklist") or []:
                        if tag:
                            blacklist.add(str(tag).lower())
                            self.spec.setdefault("blacklist", []).append(str(tag))
                            await self._save_spec()
                    await self._side_effects(target, decision)
                    if kind in ("next_target", "next_protein"):
                        break
                    if kind == "stop":
                        await self._set_job("stopped")
                        return
                    if kind == "retry":
                        failures += 1
                        if failures >= self.max_sessions:
                            await self._set_job("failed",
                                                "retry budget exhausted")
                            return
                        delay = exec_policy.backoff_seconds(failures,
                                                            self.policy)
                        if delay:
                            self.log(f"{target}: retry {failures} in "
                                     f"{delay:.0f}s")
                            await asyncio.sleep(delay)
                    # `continue` and a missing decision both mean: another session
                else:
                    await self._set_job("failed",
                                        f"{target}: session budget exhausted")
                    return
            await self._set_job("done")
        except Exception as exc:  # noqa: BLE001 - surface the reason to the UI
            await self._set_job("failed", str(exc))
            self.log(f"job failed: {exc}")

    async def _admit(self) -> None:
        """Wait for a concurrency and quota slot before starting a session."""
        deadline = time.time() + 3600
        while True:
            async with connect(self.db_path) as conn:
                allowed, reason, retry_after = await exec_policy.admit(
                    conn, self.project_id, self.policy,
                    exclude_job=self.job_id)
            if allowed:
                return
            if time.time() >= deadline:
                raise RuntimeError(f"admission refused: {reason}")
            wait = max(1.0, min(float(retry_after or 30), 60.0))
            self.log(f"admission refused ({reason}); retrying in {wait:.0f}s")
            await asyncio.sleep(wait)

    async def _session(self, target: str, budget: int, attempt: int,
                       failures: int) -> dict:
        await self._admit()
        run_id = await self._run_id(target)
        # Bind the sweep trial to its run before the session starts, so a
        # heartbeat can find the trial and prune it while it is still running.
        await self._trial("running")
        started = time.time()
        create = attempt == 1 and bool(self.spec.get("fresh_state"))
        await self.driver.prepare(target, attempt, create)
        external = await asyncio.to_thread(
            self.adapter.push, self.driver.job_spec(target, budget))
        sid = await self._session_row(run_id, "running", external)
        # The marker is what lets a later process adopt this session instead
        # of pushing a second one beside it.
        self.spec["session"] = {
            "id": sid, "external": external, "target": target,
            "protein": target, "attempt": attempt, "max_steps": int(budget),
            "failures": failures, "started_at": started,
        }
        await self._save_spec()
        self.log(f"{target} session {attempt} pushed ({external})")
        return await self._finish_session(
            target, budget, attempt, external, sid, started, failures)

    async def _resume_session(self, target: str, budget: int, attempt: int,
                              held: dict) -> dict:
        """Pick up a session whose runner died before it became terminal."""
        external = str(held.get("external") or "")
        sid = str(held.get("id") or "")
        started = float(held.get("started_at") or time.time())
        failures = int(held.get("failures") or 0)
        await self._trial("running")
        self.log(f"{target} session {attempt} outlived its runner; "
                 f"adopting {external or 'it'}")
        status = "unknown"
        delays = (5, 10, 15, 20, 30, 30)
        for attempt_idx, delay in enumerate(delays):
            try:
                status = await asyncio.to_thread(self.adapter.status, external)
            except AdapterError as exc:
                self.log(f"{target}: status probe {attempt_idx + 1} failed: {exc}")
                status = "unknown"
            if status != "unknown":
                break
            if attempt_idx < len(delays) - 1:
                await asyncio.sleep(min(delay, self.poll_s or delay))
        if status == "unknown":
            raise RuntimeError(
                f"{target}: cannot read adopted session "
                f"{external or '(no id)'}")
        if status not in TERMINAL:
            await self._wait_started(external=external)
            status = await self._wait_terminal(external=external)
        return await self._finish_session(
            target, budget, attempt, external, sid, started, failures,
            status=status)

    async def _finish_session(self, target: str, budget: int, attempt: int,
                              external: str, sid: str, started: float,
                              failures: int,
                              status: str | None = None) -> dict:
        if status is None:
            await self._wait_started(external=external)
            status = await self._wait_terminal(external=external)
        hours = (time.time() - started) / 3600.0

        out_dir = self.driver.session_output_dir(target, attempt)
        await asyncio.to_thread(os.makedirs, out_dir, exist_ok=True)
        try:
            await asyncio.to_thread(self.adapter.output,
                                    external, self.driver.output_pattern(),
                                    out_dir)
        except AdapterError as exc:
            self.log(f"{target} output download failed: {exc}")
        collected = await self.driver.collect(
            target, attempt, out_dir, status, budget)
        applied = bool(collected.get("applied"))
        note = "merged" if collected.get("merged") else str(
            collected.get("reason") or "")
        await self._end_session(sid, status, hours, note)
        if applied:
            await asyncio.to_thread(shutil.rmtree, out_dir, True)
        next_step = int(collected.get("next_step") or 0)
        self.log(f"{target} session {attempt}: {status}, "
                 + self.driver.progress(target, budget, next_step))

        # `failures` counts the sessions that already failed, so the flow sees
        # this session's crash too: "failures >= 3" stops on the third crash.
        failed_now = 0 if applied else 1
        ctx = await self.driver.context(
            target, budget, attempt, failures + failed_now, status, collected,
            next_step)
        trigger = "session.done" if applied else "session.failed"
        if status in TERMINAL and not applied and status != "complete":
            trigger = "session.failed"
        decision = self._decide(trigger, ctx)
        if next_step >= budget:
            # The target is finished whether or not the flow agrees; never
            # spend another session on it.
            decision = dict(decision)
            decision["decision"] = "next_target"
        if not decision.get("decision"):
            decision["decision"] = "continue"
        self.spec.pop("session", None)
        await self._save_spec()
        return decision

    def _decide(self, trigger: str, ctx: dict) -> dict:
        aliases = {  # canonical trigger -> names saved flows may still carry
            "session.done": ("session.done", "harvest.done"),
            "session.failed": ("session.failed",),
        }.get(trigger, (trigger,))
        found = next(((name, self.flows[name]) for name in aliases
                      if name in self.flows), None)
        if found is None:
            return self._builtin(trigger, dict(ctx, event=trigger),
                                 "built-in policy")
        name, doc = found
        # A flow saved under `harvest.done` validates against its own trigger
        # name, so the context carries the name the document declares.
        ctx = dict(ctx, event=name)
        try:
            return run_graph(doc, ctx)
        except FlowError as exc:
            self.log(f"flow error on {trigger}: {exc}; using built-in policy")
            return self._builtin(trigger, ctx, f"flow failed: {exc}")

    def _builtin(self, trigger: str, ctx: dict, reason: str) -> dict:
        budget = int(ctx.get("max_steps") or ctx.get("max_episodes") or 0)
        step = int(ctx.get("next_step") or ctx.get("next_ep") or 0)
        if budget and step >= budget:
            decision = "next_target"
        elif trigger == "session.failed":
            decision = "retry"
        else:
            decision = "continue"
        return {"decision": decision, "patch": {}, "actions": [],
                "annotations": [], "notifications": [], "blacklist": [],
                "trace": [], "reason": reason}

    async def _side_effects(self, target: str, decision: dict) -> None:
        async with connect(self.db_path) as conn:
            run = await runs_store.by_key(conn, self.project_id, target)
            run_id = run["id"] if run else ""
            for text in decision.get("annotations") or []:
                await conn.execute(sqlite_insert(Annotation).values(
                    run_id=run_id, step=None, kind="flow", text=text,
                    created_at=time.time()))
            await conn.commit()
            notes = decision.get("notifications") or []
            if notes:
                # Channels are global; a flow only decides that an alert is
                # due. Every configured channel gets the message once.
                targets = await notify.global_channels(conn)
                if targets:
                    text = notify.describe(self.project_label, target, decision)
                    await notify.deliver(
                        conn, self.project_id, run_id, targets, text,
                        {"project": self.project_id, "target": target,
                         "decision": decision.get("decision"),
                         "reason": decision.get("reason", "")},
                        log=self.log)

    # ------------------------------------------------------------- polling
    async def _job_state(self) -> str:
        async with connect(self.db_path) as conn:
            return await jobs_store.state(conn, self.job_id)

    async def _wait_started(self, timeout: int = 600,
                            external: str = "") -> None:
        end = time.time() + timeout
        while time.time() < end:
            if await self._job_state() == "canceled":
                return
            status = await asyncio.to_thread(self.adapter.status, external)
            if status in ACTIVE or status in TERMINAL:
                return
            await asyncio.sleep(15)

    async def _wait_terminal(self, timeout: float | None = None,
                             external: str = "") -> str:
        end = time.time() + (timeout or int(
            float(self.spec.get("max_hours") or 10.5) * 2 * 3600))
        while time.time() < end:
            if await self._job_state() == "canceled":
                self.log("job canceled from the monitor; stopping the session")
                try:
                    await asyncio.to_thread(self.adapter.cancel)
                except AdapterError as exc:
                    self.log(f"adapter cancel failed: {exc}")
                return "canceled"
            status = await asyncio.to_thread(self.adapter.status, external)
            if status in TERMINAL:
                return status
            await asyncio.sleep(self.poll_s)
        return "timeout"


async def load_flows(conn, project_id: str) -> dict[str, dict]:
    """Trigger name to flow document, falling back to the built-in flows."""
    out: dict[str, dict] = {}
    docs = list((await conn.execute(
        select(Flow.doc).where(Flow.project_id == project_id))).scalars().all())
    for raw in docs:
        try:
            doc = json.loads(raw)
        except ValueError:
            continue
        trigger = next((n.get("data", {}).get("event")
                        for n in doc.get("nodes", [])
                        if n.get("type") == "trigger"), None)
        if trigger:
            out[trigger] = doc
    # A project created before the generic trigger keeps its harvest flow.
    if "harvest.done" in out:
        out.setdefault("session.done", out["harvest.done"])
    for trigger in ("session.done", "session.failed"):
        if trigger not in out:
            out[trigger] = json.loads(default_for(trigger))
    return out
