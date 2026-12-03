# SPDX-License-Identifier: AGPL-3.0-or-later

"""SPICE post-train session semantics.

A queue entry is a protein tag, the budget is measured in episodes, the
training kernel reads `state/job.json`, and a finished session's
`checkpoints/posttrain` tree is merged back into the lineage state with a
regression guard. Everything else (admission, retries, flows, notifications)
is the generic executor's job.
"""
from __future__ import annotations

import asyncio
import os

from ...exec.drivers import SessionDriver
from ...store import runs as runs_store
from ...store.db import connect
from .state import (find_session_root, merge_harvest, metrics_snapshot,
                    read_latest)

HARVEST_PATTERN = (
    r"(latest\.json|checkpoints/posttrain/(?!buffer\.npz)"
    r"|data/pseudo_labels/"
    r"|runs/posttrain/[^/]+/(?:metrics|coverage)\.csv"
    r"|runs/posttrain/[^/]+/pathb_candidates(?:_failures|_motif_violations)?\.csv"
    r"|runs/posttrain/[^/]+/explosive_blacklist\.csv)")

ENV_KEYS = ("ph", "temp", "ionic", "source", "fallback")


def _num(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return None if v != v else v


class SpiceDriver(SessionDriver):
    name = "spice"
    unit = "episodes"

    # ---------------------------------------------------------------- paths
    def build_dir(self) -> str:
        return str((self.config.get("source") or {}).get("build_dir") or "")

    def work_dir(self) -> str:
        return self.build_dir() or os.getcwd()

    def state_dir(self) -> str:
        return os.path.join(self.build_dir(), "state") if self.build_dir() \
            else os.path.join(os.getcwd(), "state")

    def output_root(self) -> str:
        return os.path.join(self.work_dir(), "harvest")

    def job_file(self) -> str:
        return os.path.join(self.state_dir(), "job.json")

    def output_pattern(self) -> str:
        return str((self.config.get("exec") or {}).get(
            "harvest_pattern", HARVEST_PATTERN))

    # ---------------------------------------------------------------- queue
    def progress(self, target: str, budget: int, next_step: int) -> str:
        return f"{target}: next_ep={next_step}/{budget}"

    # ------------------------------------------------------------------ job
    def env_for(self, target: str) -> dict | None:
        env = super().env_for(target) or {}
        if not env:
            return None
        selected = {key: env.get(key) for key in ENV_KEYS
                    if env.get(key) is not None}
        return selected or None

    def job_payload(self, target: str, budget: int) -> dict:
        payload = super().job_payload(target, budget)
        payload.update({"pdb": target.upper(), "tag": target,
                        "max_episodes": int(budget)})
        return payload

    async def prepare(self, target: str, attempt: int, create: bool) -> None:
        await asyncio.to_thread(
            os.makedirs,
            os.path.join(self.state_dir(), "checkpoints", "posttrain"),
            exist_ok=True)
        await super().prepare(target, attempt, create)

    # --------------------------------------------------------------- state
    async def already_done(self, target: str, budget: int) -> bool:
        async with connect(self.db_path) as conn:
            run = await runs_store.by_key(conn, self.project_id, target)
        summary = (run or {}).get("summary") or {}
        try:
            if int(summary.get("episodes") or 0) >= int(budget):
                return True
        except (TypeError, ValueError):
            pass
        try:
            latest = await asyncio.to_thread(read_latest, self.state_dir())
        except (OSError, ValueError):
            return False
        return (str(latest.get("tag") or "").lower() == target
                and int(latest.get("next_episode") or 0) >= int(budget))

    def merge_path(self, path: str) -> dict:
        root = find_session_root(path) or path
        if not os.path.isdir(root):
            raise FileNotFoundError(path)
        return merge_harvest(root, self.state_dir())

    async def collect(self, target: str, attempt: int, out_dir: str,
                      status: str, budget: int = 0) -> dict:
        root = await asyncio.to_thread(find_session_root, out_dir)
        merged = {"merged": False, "reason": "no checkpoint in output",
                  "next_episode": 0}
        if root:
            merged = await asyncio.to_thread(
                merge_harvest, root, self.state_dir())
        # A runner that died after copying a harvest but before clearing its
        # marker sees "not ahead" on the retry. That harvest is already in
        # the state directory, so the session succeeded.
        applied = bool(merged["merged"]) or (
            "is not ahead of state" in str(merged.get("reason") or ""))
        next_step = int(merged.get("next_episode")
                        or (await asyncio.to_thread(
                            read_latest, self.state_dir())).get("next_episode", 0)
                        or 0)
        return {**merged, "applied": applied, "next_step": next_step,
                "merged": merged["merged"], "root": root or ""}

    async def context(self, target: str, budget: int, attempt: int,
                      failures: int, status: str, collected: dict,
                      next_step: int) -> dict:
        snap = await asyncio.to_thread(
            metrics_snapshot, self.state_dir(), target)
        async with connect(self.db_path) as conn:
            run = await runs_store.by_key(conn, self.project_id, target) or {}
        summary = run.get("summary") or {}
        return {
            "event": "", "target": target, "run": target, "tag": target,
            # Kept for saved SPICE flows written before the generic name.
            "protein": target.upper(),
            "project": self.project_id,
            "max_steps": budget, "max_episodes": budget,
            "next_step": next_step, "next_ep": next_step,
            "session": attempt, "failures": failures, "status": status,
            "merged": bool(collected.get("merged")),
            "harvest_reason": collected.get("reason", ""),
            "has_checkpoint": next_step > 0,
            "last_q": _num(snap.get("b_q_mean")) or summary.get("last_q"),
            "best_q": summary.get("best_q"),
            "survivors": _num(snap.get("n_survivors")),
            "episode": _num(snap.get("ep")),
            "summary": summary,
        }
