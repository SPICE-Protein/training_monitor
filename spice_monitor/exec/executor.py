# SPDX-License-Identifier: AGPL-3.0-or-later

"""The refill loop, driven by a flow instead of hardcoded policy.

One protein at a time. Each session: write the job into the state directory,
version the state dataset, push the kernel, poll until it is terminal,
harvest, merge with the regression guard, then ask the project's flow what to
do next. The flow only returns a decision; applying it is the executor's job,
and an invalid or crashing flow falls back to "keep going".

The loop is a coroutine. Pushing, polling and harvesting are subprocess or
SSH work, so each call runs on a worker thread while the loop keeps its
place; the database work happens between those calls on the event loop.
"""
from __future__ import annotations

import asyncio
import csv
import json
import os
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
from .flow import notify
from .flow.defaults import default_for
from .flow.runtime import FlowError, run_graph
from .state_store import find_session_root, merge_harvest, read_latest, write_job

HARVEST_PATTERN = (
    r"(latest\.json|checkpoints/posttrain/(?!buffer\.npz)"
    r"|data/pseudo_labels/"
    r"|runs/posttrain/[^/]+/(?:metrics|coverage)\.csv"
    r"|runs/posttrain/[^/]+/pathb_candidates(?:_failures|_motif_violations)?\.csv"
    r"|runs/posttrain/[^/]+/explosive_blacklist\.csv)")


def metrics_snapshot(state_dir: str, tag: str) -> dict:
    """Last row of a protein's metrics.csv, read directly.

    The watcher may be a few seconds behind; the decision needs the numbers
    from the session that just finished.
    """
    path = os.path.join(state_dir, "runs", "posttrain", tag, "metrics.csv")
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace",
                  newline="") as f:
            rows = list(csv.reader(f))
    except OSError:
        return {}
    if len(rows) < 2:
        return {}
    header, last = rows[0], rows[-1]
    out = {}
    for key, cell in zip(header, last):
        try:
            value = float(cell)
        except ValueError:
            out[key] = cell
            continue
        out[key] = None if value != value else value
    return out


def _num(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return None if v != v else v


class JobRunner:
    """Runs one exec_jobs row to completion. Await `run()`."""

    def __init__(self, db_path: str, project_id: str, job_id: str,
                 adapter, state_store, config: dict, flows: dict[str, dict],
                 poll_s: int = 120, max_sessions: int = 20,
                 logger=print, project_label: str = ""):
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
        src = (config.get("source") or {})
        self.build_dir = src.get("build_dir", "")
        self.state_dir = os.path.join(self.build_dir, "state") if self.build_dir \
            else os.path.join(os.getcwd(), "state")
        self.harvest_dir = os.path.join(self.build_dir or os.getcwd(), "harvest")
        self.spec = {}
        self.policy = exec_policy.load(config)
        self.trial_run_id = ""
        self.trial_closed = False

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
                           harvest: str) -> None:
        async with connect(self.db_path) as conn:
            await conn.execute(sql_update(RunSession).where(
                RunSession.id == sid).values(
                state=state, ended_at=time.time(), gpu_hours=hours,
                harvest_state=harvest))
            await conn.commit()

    def _env_for(self, protein: str) -> dict | None:
        """The environment job.json carries for this protein.

        A project can keep a per-run manifest (the SPICE lineage records its
        measured pH, temperature and ionic strength there); without one the
        job-level `env` applies to every session.
        """
        env = dict(self.spec.get("env") or {})
        path = (self.config.get("exec") or {}).get("env_manifest") or ""
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    manifest = json.load(f)
            except (OSError, ValueError):
                manifest = {}
            found = manifest.get(protein.lower()) or manifest.get(protein)
            if isinstance(found, dict):
                env = {key: found.get(key) for key in
                       ("ph", "temp", "ionic", "source", "fallback")
                       if found.get(key) is not None}
        return env or None

    def _heartbeat(self) -> dict:
        """Where the session posts its per-episode progress.

        Kaggle exposes nothing until a session ends, so the training loop
        sends one small JSON per episode. The token lives in a file rather
        than the project config so it stays out of the settings page; both
        keys travel only in the state dataset's private `job.json`.
        """
        cfg = self.config.get("exec") or {}
        url = str(cfg.get("heartbeat_url") or "")
        token = str(cfg.get("heartbeat_token") or "")
        path = str(cfg.get("heartbeat_token_file") or "")
        if not token and path:
            try:
                with open(path, encoding="utf-8") as f:
                    token = f.read().strip()
            except OSError:
                token = ""
        if not url or not token:
            return {}
        return {"heartbeat_url": url, "heartbeat_token": token}

    async def _already_done(self, key: str, max_ep: int) -> bool:
        """True when the run's summary already reached this job's target.

        The state directory is checked too: a restart can land between a
        merge and the next ingest scan, and the checkpoint on disk is ahead
        of the database for those few seconds.
        """
        async with connect(self.db_path) as conn:
            run = await runs_store.by_key(conn, self.project_id, key)
        summary = (run or {}).get("summary") or {}
        try:
            if int(summary.get("episodes") or 0) >= int(max_ep):
                return True
        except (TypeError, ValueError):
            pass
        try:
            latest = await asyncio.to_thread(read_latest, self.state_dir)
        except (OSError, ValueError):
            return False
        return (str(latest.get("tag") or "").lower() == key
                and int(latest.get("next_episode") or 0) >= int(max_ep))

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
        await self._set_job("running")
        await self._trial("running")
        queue = [str(t).lower() for t in self.spec.get("queue", [])]
        overrides = {str(k).lower(): int(v)
                     for k, v in (self.spec.get("overrides") or {}).items()}
        blacklist = set(self.spec.get("blacklist") or [])
        # A session recorded by a runner that stopped is adopted, not pushed
        # again: the remote kernel may still be alive, and a second push would
        # spend a second slot on work the first one is already doing.
        held = self.spec.get("session")
        if not isinstance(held, dict):
            held = {}
        try:
            for protein in queue:
                if protein in blacklist:
                    self.log(f"{protein} is blacklisted; skipping")
                    continue
                max_ep = overrides.get(protein,
                                       int(self.spec.get("max_episodes") or 40))
                if (held.get("protein") != protein
                        and await self._already_done(protein, max_ep)):
                    self.log(f"{protein} already reached {max_ep} episodes; "
                             f"skipping")
                    continue
                self.spec["current"] = protein
                await self._save_spec()
                failures = 0
                first = 1
                if held.get("protein") == protein:
                    failures = int(held.get("failures") or 0)
                    first = max(1, int(held.get("attempt") or 1))
                for attempt in range(first, self.max_sessions + 1):
                    if (held.get("protein") == protein
                            and int(held.get("attempt") or 0) == attempt):
                        decision = await self._resume_session(
                            protein, max_ep, attempt, held)
                        held = {}
                    else:
                        decision = await self._session(protein, max_ep,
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
                    await self._side_effects(protein, decision)
                    if kind in ("next_protein", "next_target"):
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
                            self.log(f"{protein}: retry {failures} in "
                                     f"{delay:.0f}s")
                            await asyncio.sleep(delay)
                    # `continue` and a missing decision both mean: another session
                else:
                    await self._set_job("failed",
                                        f"{protein}: session budget exhausted")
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

    async def _session(self, protein: str, max_ep: int, attempt: int,
                       failures: int) -> dict:
        await self._admit()
        kernel_id = (self.config.get("exec") or {}).get("kernel_id", "")
        job = {"pdb": protein.upper(), "tag": protein,
               "max_episodes": int(max_ep),
               "max_hours": float(self.spec.get("max_hours") or 10.5),
               "kernel_id": kernel_id}
        env = self._env_for(protein)
        if env:
            job["env"] = env
        job.update(self._heartbeat())
        await asyncio.to_thread(write_job, self.state_dir, job)
        run_id = await self._run_id(protein)
        # Bind the sweep trial to its run before the session starts, so a
        # heartbeat can find the trial and prune it while it is still running.
        await self._trial("running")
        started = time.time()
        create = attempt == 1 and bool(self.spec.get("fresh_state"))
        await asyncio.to_thread(
            self.state_store.prepare, f"{protein}: session {attempt} start",
            create)
        external = await asyncio.to_thread(
            self.adapter.push, self._job_spec(protein, max_ep))
        sid = await self._session_row(run_id, "running", external)
        # The marker is what lets a later process adopt this session instead
        # of pushing a second one beside it.
        self.spec["session"] = {
            "id": sid, "external": external, "protein": protein,
            "attempt": attempt, "max_ep": int(max_ep),
            "failures": failures, "started_at": started,
        }
        await self._save_spec()
        self.log(f"{protein} session {attempt} pushed ({external})")
        return await self._finish_session(
            protein, max_ep, attempt, external, sid, started, failures)

    async def _resume_session(self, protein: str, max_ep: int, attempt: int,
                              held: dict) -> dict:
        """Pick up a session whose runner died before it became terminal."""
        external = str(held.get("external") or "")
        sid = str(held.get("id") or "")
        started = float(held.get("started_at") or time.time())
        failures = int(held.get("failures") or 0)
        await self._trial("running")
        self.log(f"{protein} session {attempt} outlived its runner; "
                 f"adopting {external or 'it'}")
        status = "unknown"
        for _ in range(3):
            status = await asyncio.to_thread(self.adapter.status, external)
            if status != "unknown":
                break
            await asyncio.sleep(self.poll_s or 5)
        if status == "unknown":
            raise RuntimeError(
                f"{protein}: cannot read adopted session "
                f"{external or '(no id)'}")
        if status not in TERMINAL:
            await self._wait_started(external=external)
            status = await self._wait_terminal(external=external)
        return await self._finish_session(
            protein, max_ep, attempt, external, sid, started, failures,
            status=status)

    async def _finish_session(self, protein: str, max_ep: int, attempt: int,
                              external: str, sid: str, started: float,
                              failures: int,
                              status: str | None = None) -> dict:
        if status is None:
            await self._wait_started(external=external)
            status = await self._wait_terminal(external=external)
        hours = (time.time() - started) / 3600.0

        out_dir = os.path.join(self.harvest_dir, f"{protein}_s{attempt:02d}")
        await asyncio.to_thread(os.makedirs, out_dir, exist_ok=True)
        pattern = (self.config.get("exec") or {}).get("harvest_pattern",
                                                      HARVEST_PATTERN)
        try:
            await asyncio.to_thread(self.adapter.output, external, pattern,
                                    out_dir)
        except AdapterError as exc:
            self.log(f"{protein} output download failed: {exc}")
        root = await asyncio.to_thread(find_session_root, out_dir)
        merged = {"merged": False, "reason": "no checkpoint in output",
                  "next_episode": 0}
        if root:
            merged = await asyncio.to_thread(merge_harvest, root, self.state_dir)
        # A runner that died after copying a harvest but before clearing its
        # marker sees "not ahead" on the retry. That harvest is already in
        # the state directory, so the session succeeded.
        applied = bool(merged["merged"]) or (
            "is not ahead of state" in str(merged.get("reason") or ""))
        await self._end_session(sid, status, hours,
                                "merged" if applied else merged["reason"])
        if applied:
            import shutil
            await asyncio.to_thread(shutil.rmtree, out_dir, True)
        next_ep = int(merged.get("next_episode")
                      or (await asyncio.to_thread(
                          read_latest, self.state_dir)).get("next_episode", 0)
                      or 0)
        self.log(f"{protein} session {attempt}: {status}, "
                 f"next_ep={next_ep}/{max_ep}")

        # `failures` counts the sessions that already failed, so the flow sees
        # this session's crash too: "failures >= 3" stops on the third crash.
        failed_now = 0 if applied else 1
        view = {**merged, "merged": applied}
        ctx = await self._context(protein, max_ep, attempt,
                                  failures + failed_now, status, view, next_ep)
        trigger = "harvest.done" if applied else "session.failed"
        if status in TERMINAL and not applied and status != "complete":
            trigger = "session.failed"
        decision = self._decide(trigger, ctx)
        if next_ep >= max_ep:
            # The protein is finished whether or not the flow agrees; never
            # spend another session on it.
            decision = dict(decision)
            decision["decision"] = "next_protein"
        if not decision.get("decision"):
            decision["decision"] = "continue"
        self.spec.pop("session", None)
        await self._save_spec()
        return decision

    async def _context(self, protein, max_ep, attempt, failures, status, merged,
                       next_ep) -> dict:
        snap = await asyncio.to_thread(metrics_snapshot, self.state_dir, protein)
        async with connect(self.db_path) as conn:
            run = await runs_store.by_key(conn, self.project_id, protein) or {}
        summary = run.get("summary") or {}
        return {
            "event": "", "tag": protein, "protein": protein.upper(),
            "project": self.project_id, "max_episodes": max_ep,
            "next_ep": next_ep, "session": attempt, "failures": failures,
            "status": status, "merged": bool(merged.get("merged")),
            "harvest_reason": merged.get("reason", ""),
            "has_checkpoint": next_ep > 0,
            "last_q": _num(snap.get("b_q_mean")) or summary.get("last_q"),
            "best_q": summary.get("best_q"),
            "survivors": _num(snap.get("n_survivors")),
            "episode": _num(snap.get("ep")),
        }

    def _decide(self, trigger: str, ctx: dict) -> dict:
        ctx = dict(ctx, event=trigger)
        doc = self.flows.get(trigger)
        if doc is None:
            return {"decision": "next_protein" if ctx["next_ep"] >= ctx["max_episodes"]
                    else ("retry" if trigger == "session.failed" else "continue"),
                    "patch": {}, "actions": [], "annotations": [],
                    "notifications": [], "blacklist": [], "trace": [],
                    "reason": "built-in policy"}
        try:
            return run_graph(doc, ctx)
        except FlowError as exc:
            self.log(f"flow error on {trigger}: {exc}; using built-in policy")
            return {"decision": "next_protein" if ctx["next_ep"] >= ctx["max_episodes"]
                    else ("retry" if trigger == "session.failed" else "continue"),
                    "patch": {}, "actions": [], "annotations": [],
                    "notifications": [], "blacklist": [], "trace": [],
                    "reason": f"flow failed: {exc}"}

    async def _side_effects(self, protein: str, decision: dict) -> None:
        async with connect(self.db_path) as conn:
            run = await runs_store.by_key(conn, self.project_id, protein)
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
                    text = notify.describe(self.project_label, protein, decision)
                    await notify.deliver(
                        conn, self.project_id, run_id, targets, text,
                        {"project": self.project_id, "protein": protein,
                         "decision": decision.get("decision"),
                         "reason": decision.get("reason", "")},
                        log=self.log)

    # ------------------------------------------------------------- polling
    async def _job_state(self) -> str:
        async with connect(self.db_path) as conn:
            return await jobs_store.state(conn, self.job_id)

    def _job_spec(self, protein: str, max_ep: int):
        from ..adapters.base import JobSpec
        return JobSpec(run_key=protein, max_episodes=max_ep,
                       max_hours=float(self.spec.get("max_hours") or 10.5),
                       extra=dict(self.config.get("exec") or {}),
                       env=self.spec.get("env"))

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
    for trigger in ("harvest.done", "session.failed"):
        if trigger not in out:
            out[trigger] = json.loads(default_for(trigger))
    return out