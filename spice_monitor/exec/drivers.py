# SPDX-License-Identifier: AGPL-3.0-or-later

"""How a session differs between pipelines.

`JobRunner` owns what every pipeline shares: the job row, admission, pushing a
session, polling it, retrying it and asking a flow for the next decision. A
driver owns the part that depends on the training code: what a queue entry
means, when a run has reached its budget, what the job payload looks like,
and how a finished session's output is folded back into project state.

The generic driver treats every queue entry as a run key and a completed
session as success. A profile such as SPICE registers a driver that also
merges the session's state directory and guards it against rewinding.
"""
from __future__ import annotations

import asyncio
import json
import os

from ..adapters.base import JobSpec
from ..store import runs as runs_store
from ..store.db import connect


def spec_targets(spec: dict) -> list[str]:
    """Queue entries. `targets` is the current name; `queue` still works."""
    values = spec.get("targets")
    if values is None:
        values = spec.get("queue")
    if isinstance(values, str):
        values = values.replace(",", " ").split()
    out: list[str] = []
    for value in values or []:
        key = str(value).strip().lower()
        if key and key not in out:
            out.append(key)
    return out


def spec_budget(spec: dict, target: str = "", default: int = 40) -> int:
    """The per-target budget. `max_steps` is current; `max_episodes` still works."""
    overrides = spec.get("overrides") or {}
    if target:
        found = overrides.get(target) or overrides.get(target.lower())
        if found is not None:
            try:
                return int(found)
            except (TypeError, ValueError):
                pass
    for key in ("max_steps", "max_episodes"):
        value = spec.get(key)
        if value not in (None, ""):
            try:
                return int(value)
            except (TypeError, ValueError):
                continue
    return int(default)


def spec_blacklist(spec: dict) -> set[str]:
    return {str(item).strip().lower() for item in spec.get("blacklist") or []
            if str(item).strip()}


def _summary(run: dict | None) -> dict:
    value = (run or {}).get("summary") or {}
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return {}
    return value


class SessionDriver:
    """Generic session semantics: one run key, one step budget, no state merge."""

    name = "generic"
    unit = "steps"

    def __init__(self, db_path: str, project_id: str, config: dict,
                 spec: dict, state_store=None, adapter=None, logger=print):
        self.db_path = db_path
        self.project_id = project_id
        self.config = config or {}
        self.spec = spec or {}
        self.state_store = state_store
        self.adapter = adapter
        self.log = logger

    # ---------------------------------------------------------------- queue
    def targets(self, spec: dict | None = None) -> list[str]:
        return spec_targets(spec if spec is not None else self.spec)

    def budget(self, spec: dict | None = None, target: str = "") -> int:
        return spec_budget(spec if spec is not None else self.spec, target)

    def progress(self, target: str, budget: int, next_step: int) -> str:
        return (f"{target}: {next_step}/{budget} steps")

    # ---------------------------------------------------------------- state
    def work_dir(self) -> str:
        return str((self.config.get("exec") or {}).get("work_dir")
                   or os.getcwd())

    def state_dir(self) -> str:
        return str((self.config.get("exec") or {}).get("state_dir") or "")

    def output_root(self) -> str:
        return os.path.join(self.work_dir(), "sessions")

    def output_pattern(self) -> str:
        return str((self.config.get("exec") or {}).get("harvest_pattern")
                   or (self.config.get("exec") or {}).get("output_pattern")
                   or "")

    def session_output_dir(self, target: str, attempt: int) -> str:
        return os.path.join(self.output_root(), f"{target}_s{attempt:02d}")

    def env_for(self, target: str) -> dict | None:
        """The environment a session carries for one target.

        A project can keep a per-run manifest; without one the job-level
        `env` applies to every session.
        """
        env = dict(self.spec.get("env") or {})
        path = (self.config.get("exec") or {}).get("env_manifest") or ""
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    manifest = json.load(f)
            except (OSError, ValueError):
                manifest = {}
            found = manifest.get(target.lower()) or manifest.get(target)
            if isinstance(found, dict):
                env.update(found)
        return env or None

    def heartbeat(self) -> dict:
        """Where a running session posts progress.

        Kaggle exposes nothing until a session ends, so a training loop that
        wants live points posts one small JSON per step. The token lives in a
        file rather than the project config so it stays out of the settings
        page; both keys travel only in the session's private job file.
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

    def job_spec(self, target: str, budget: int) -> JobSpec:
        return JobSpec(
            run_key=target, max_steps=int(budget),
            max_hours=float(self.spec.get("max_hours") or 10.5),
            extra=dict(self.config.get("exec") or {}),
            env=self.env_for(target) or self.spec.get("env"))

    def job_payload(self, target: str, budget: int) -> dict:
        payload = {
            "target": target,
            "max_steps": int(budget),
            "max_hours": float(self.spec.get("max_hours") or 10.5),
            "kernel_id": (self.config.get("exec") or {}).get("kernel_id", ""),
            "project": self.project_id,
        }
        env = self.env_for(target)
        if env:
            payload["env"] = env
        payload.update(self.heartbeat())
        return payload

    def job_file(self) -> str:
        return ""

    async def prepare(self, target: str, attempt: int, create: bool) -> None:
        payload = self.job_payload(target, self.budget(self.spec, target))
        path = self.job_file()
        if path:
            await asyncio.to_thread(self._write_job, path, payload)
        if self.state_store is not None:
            await asyncio.to_thread(
                self.state_store.prepare,
                f"{target}: session {attempt} start", create)

    @staticmethod
    def _write_job(path: str, payload: dict) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)

    async def already_done(self, target: str, budget: int) -> bool:
        async with connect(self.db_path) as conn:
            run = await runs_store.by_key(conn, self.project_id, target)
        summary = _summary(run)
        steps = summary.get("steps")
        if steps is None:
            steps = summary.get("episodes")
        try:
            if int(steps or 0) >= int(budget):
                return True
        except (TypeError, ValueError):
            pass
        return summary.get("complete") is True

    # --------------------------------------------------------------- output
    def merge_path(self, path: str) -> dict:
        """Merge a directory that was produced outside a session.

        Only a profile with a state layout can answer; the generic driver
        has nothing to merge.
        """
        return {"merged": False, "next_step": 0,
                "reason": "this profile has no state directory to merge into"}

    async def collect(self, target: str, attempt: int, out_dir: str,
                      status: str, budget: int = 0) -> dict:
        """Fold a finished session's output into state.

        The generic driver has no state directory: a session that ended
        `complete` is applied, and its progress comes from the run summary.
        """
        async with connect(self.db_path) as conn:
            run = await runs_store.by_key(conn, self.project_id, target)
        summary = _summary(run)
        next_step = summary.get("steps")
        if next_step is None:
            next_step = summary.get("episodes")
        try:
            next_step = int(next_step or 0)
        except (TypeError, ValueError):
            next_step = 0
        applied = status == "complete"
        # A trainer that reports no step count has finished its target: one
        # completed session is the whole unit of work, not the first of 40.
        if applied and not next_step:
            next_step = int(budget or 1)
        return {"merged": False, "applied": applied,
                "reason": "" if applied else f"session ended {status}",
                "next_step": next_step}

    async def context(self, target: str, budget: int, attempt: int,
                      failures: int, status: str, collected: dict,
                      next_step: int) -> dict:
        async with connect(self.db_path) as conn:
            run = await runs_store.by_key(conn, self.project_id, target) or {}
        summary = _summary(run)
        return {
            "event": "", "target": target, "run": target, "tag": target,
            "project": self.project_id,
            "max_steps": budget, "max_episodes": budget,
            "next_step": next_step, "next_ep": next_step,
            "session": attempt, "failures": failures, "status": status,
            "merged": bool(collected.get("merged")),
            "reason": collected.get("reason", ""),
            "has_checkpoint": next_step > 0,
            "summary": summary,
        }


DRIVERS: dict[str, type[SessionDriver]] = {}


def register(name: str, cls: type[SessionDriver]) -> None:
    DRIVERS[name] = cls


def driver_for(name: str) -> type[SessionDriver]:
    # Importing the profile registry registers profile drivers. The executor
    # itself must not import a profile.
    from ..profiles import registry as _profiles  # noqa: F401
    return DRIVERS.get(name or "generic", SessionDriver)


def make(name: str, **kwargs) -> SessionDriver:
    return driver_for(name)(**kwargs)
