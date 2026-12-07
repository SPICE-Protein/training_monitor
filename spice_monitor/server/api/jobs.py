# SPDX-License-Identifier: AGPL-3.0-or-later

"""Starting executor jobs from a route or from the refill scheduler."""
from __future__ import annotations

import asyncio
import os

from ...exec import placement
from ...exec.drivers import driver_for
from ...exec.executor import JobRunner, load_flows
from ...exec.graph.runtime import GraphRunner
from ...exec.state_store import for_session
from ...profiles import registry as profiles
from ...store import jobs as jobs_store


def _track_task(app, key: str, runner) -> None:
    """Run a job or graph in the app's loop, and forget it when it ends.

    The dictionaries are what shutdown cancels; dropping an entry on
    completion keeps them from growing with the history of the process.
    """
    graph = isinstance(runner, GraphRunner)
    runners = app.state.graph_runners if graph else app.state.runners
    tasks = app.state.graph_tasks if graph else app.state.runner_tasks
    runners[key] = runner
    task = asyncio.create_task(runner.run(),
                               name=f"{'graph' if graph else 'job'}-{key}")
    tasks[key] = task

    def _done(_task):
        tasks.pop(key, None)
        runners.pop(key, None)

    task.add_done_callback(_done)


async def start_job(app, conn, project: dict, spec: dict,
                    flow_id: str | None = None) -> str:
    """Create a job row and start its runner.

    The HTTP route and the refill scheduler both call this, so an automatic
    job and a person's job go through the same placement, adapters and flows.
    """
    job_id = await jobs_store.create(conn, project["id"], spec, flow_id)
    await conn.commit()
    try:
        await _start_runner(app, conn, project, job_id)
    except Exception as exc:
        await jobs_store.set_state(conn, job_id, "failed", str(exc))
        await conn.commit()
        raise
    return job_id


async def _start_runner(app, conn, project: dict, job_id: str) -> None:
    from ...adapters import registry

    config = dict(project["config"])
    exec_cfg = config.get("exec") or {}
    spec = await jobs_store.spec(conn, job_id)
    declared = bool(config.get("placements"))
    chosen = placement.resolve(
        config, {"push", "status", "output"},
        float(spec.get("max_hours") or exec_cfg.get("max_hours") or 0),
        spec.get("budget"))
    if chosen is None and declared:
        raise RuntimeError("no placement can take this session")
    if chosen is not None:
        exec_cfg = chosen.get("exec") or {}
        config["adapter"] = chosen["adapter"]
        spec["placement"] = chosen.get("label") or chosen["adapter"]
        await jobs_store.save_spec(conn, job_id, spec)
        await conn.commit()
    from ...compute import accounts as compute_accounts
    try:
        exec_cfg = await compute_accounts.resolve_exec(
            conn, app.state.db_path, config.get("adapter", "none"), exec_cfg)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    build = (config.get("source") or {}).get("build_dir") or ""
    if build:
        # A Colab adapter uploads the source build directory when the project
        # names no explicit `upload_dir`.
        exec_cfg["project_build_dir"] = build
    config["exec"] = exec_cfg
    adapter = registry.build(config.get("adapter", "none"), exec_cfg)
    driver_cls = driver_for(profiles.get(project.get("kind")).driver)
    probe = driver_cls(app.state.db_path, project["id"], config, spec,
                       adapter=adapter)
    state_dir = probe.state_dir()
    store = for_session(
        adapter, state_dir,
        os.path.join(build, "state_pkg") if build else "")
    flows = await load_flows(conn, project["id"])
    runner = JobRunner(app.state.db_path, project["id"], job_id, adapter,
                       store, config, flows,
                       poll_s=int(app.state.poll_seconds),
                       project_label=project["slug"],
                       profile=project.get("kind") or "")
    _track_task(app, job_id, runner)
