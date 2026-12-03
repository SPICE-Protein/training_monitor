# SPDX-License-Identifier: AGPL-3.0-or-later

"""Auto-refill: when a project's next job should start, and when it must not."""

import asyncio
import json
from types import SimpleNamespace

from spice_monitor.exec.refill import pending, tick
from spice_monitor.server import api as api_module
from spice_monitor.server import app as app_module
from spice_monitor.store import db
from spice_monitor.store.models import ExecJob, Org, Project, Run

from sync_store import add, init_db


def _project(db_path, refill=None, config=None):
    add(db_path, Org, id="o", slug="o", name="o", created_at=0)
    body = {"adapter": "local", **(config or {})}
    if refill is not None:
        body["refill"] = refill
    add(db_path, Project, id="p", org_id="o", slug="p", name="p",
        kind="spice-posttrain", config=json.dumps(body), created_at=0)


def _run(db_path, key, episodes=0, state="queued", created=0.0):
    add(db_path, Run, id=f"r-{key}", project_id="p", key=key, name=key,
        state=state, created_at=created, updated_at=created,
        summary=json.dumps({"episodes": episodes, "max_episodes": 20}))


def _job(db_path, state, spec=None, created=0.0):
    add(db_path, ExecJob, id=f"j-{state}-{created}", project_id="p",
        state=state, spec=json.dumps(spec or {}), created_at=created,
        updated_at=created)


class Starter:
    def __init__(self):
        self.specs = []

    async def __call__(self, conn, project, spec):
        self.specs.append(spec)
        return f"job{len(self.specs)}"


def test_pending_follows_the_queue_and_drops_finished_runs(tmp_path):
    path = str(tmp_path / "m.db")
    init_db(path)
    _project(path, refill={"enabled": True, "queue": ["a", "b", "c"],
                           "max_episodes": 20})
    _run(path, "a", episodes=20, state="done")
    _run(path, "b", episodes=3, state="partial")

    async def go():
        async with db.connect(path) as conn:
            project = {"id": "p"}
            return await pending(conn, project,
                                 {"queue": ["a", "b", "c"],
                                  "max_episodes": 20})

    assert asyncio.run(go()) == ["b", "c"]


def test_pending_uses_unfinished_runs_when_no_queue_is_given(tmp_path):
    path = str(tmp_path / "m.db")
    init_db(path)
    _project(path, refill={"enabled": True, "max_episodes": 2})
    _run(path, "late", episodes=1, created=2.0)
    _run(path, "early", episodes=1, created=1.0)
    _run(path, "done", episodes=2, state="done", created=0.5)

    async def go():
        async with db.connect(path) as conn:
            return await pending(conn, {"id": "p"},
                                 {"max_episodes": 2})

    assert asyncio.run(go()) == ["early", "late"]


def test_tick_starts_one_job_for_an_idle_project(tmp_path):
    path = str(tmp_path / "m.db")
    init_db(path)
    _project(path, refill={"enabled": True, "queue": ["a", "b"],
                           "max_episodes": 3, "max_hours": 4})
    _run(path, "a", episodes=1)
    starter = Starter()
    assert asyncio.run(tick(path, starter)) == ["job1"]
    assert starter.specs[0]["targets"] == ["a", "b"]
    assert starter.specs[0]["refill"] is True
    assert starter.specs[0]["max_steps"] == 3
    assert starter.specs[0]["max_hours"] == 4


def test_tick_waits_while_a_job_is_active(tmp_path):
    path = str(tmp_path / "m.db")
    init_db(path)
    _project(path, refill={"enabled": True, "queue": ["a"]})
    _run(path, "a", episodes=1)
    _job(path, "running")
    starter = Starter()
    assert asyncio.run(tick(path, starter)) == []
    assert starter.specs == []


def test_tick_leaves_a_failed_job_to_a_person(tmp_path):
    path = str(tmp_path / "m.db")
    init_db(path)
    _project(path, refill={"enabled": True, "queue": ["a"]})
    _run(path, "a", episodes=1)
    _job(path, "failed")
    starter = Starter()
    assert asyncio.run(tick(path, starter)) == []
    assert starter.specs == []


def test_tick_carries_the_blacklist_from_the_last_job(tmp_path):
    path = str(tmp_path / "m.db")
    init_db(path)
    _project(path, refill={"enabled": True, "queue": ["bad", "ok"],
                           "max_episodes": 5})
    _run(path, "bad", episodes=1)
    _run(path, "ok", episodes=1)
    _job(path, "done", spec={"queue": ["bad"], "blacklist": ["bad"]})
    starter = Starter()
    assert asyncio.run(tick(path, starter)) == ["job1"]
    assert starter.specs[0]["targets"] == ["ok"]
    assert starter.specs[0]["blacklist"] == ["bad"]


def test_tick_ignores_a_project_that_did_not_opt_in(tmp_path):
    path = str(tmp_path / "m.db")
    init_db(path)
    _project(path)
    _run(path, "a", episodes=1)
    starter = Starter()
    assert asyncio.run(tick(path, starter)) == []
    assert starter.specs == []


def test_tick_does_nothing_for_a_watch_only_project(tmp_path):
    path = str(tmp_path / "m.db")
    init_db(path)
    _project(path, refill={"enabled": True, "queue": ["a"]},
             config={"adapter": "none"})
    _run(path, "a", episodes=1)
    starter = Starter()
    assert asyncio.run(tick(path, starter)) == []
    assert starter.specs == []


def test_tick_does_nothing_when_every_run_is_finished(tmp_path):
    path = str(tmp_path / "m.db")
    init_db(path)
    _project(path, refill={"enabled": True, "max_episodes": 20})
    _run(path, "a", episodes=20, state="done")
    starter = Starter()
    assert asyncio.run(tick(path, starter)) == []
    assert starter.specs == []


def test_startup_restarts_the_runner_of_an_active_job(tmp_path, monkeypatch):
    path = str(tmp_path / "m.db")
    init_db(path)
    _project(path)
    _job(path, "running")
    seen = []

    async def fake_start_runner(app, conn, project, job_id):
        seen.append((job_id, project["config"]))

    monkeypatch.setattr(api_module, "_start_runner", fake_start_runner)
    app = SimpleNamespace(state=SimpleNamespace(db_path=path))
    asyncio.run(app_module._resume_exec_jobs(app))
    assert [item[0] for item in seen] == ["j-running-0.0"]