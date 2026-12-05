# SPDX-License-Identifier: AGPL-3.0-or-later

"""Profiles keep one pipeline's conventions out of the core."""

import json
import sqlite3

from sqlalchemy import select

from spice_monitor.exec.drivers import SessionDriver, driver_for, spec_targets
from spice_monitor.exec.executor import JobRunner
from spice_monitor.exec.flow.defaults import session_flow
from spice_monitor.exec.flow.runtime import run_graph
from spice_monitor.exec.state_store import LocalStateStore
from spice_monitor.profiles import registry as profiles
from spice_monitor.sources import registry as sources
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import ExecJob, Org, Project, RunSession

from sync_store import add, first


def test_generic_is_the_fallback_and_spice_declares_its_own_parts():
    generic = profiles.get("")
    assert generic.key == "generic"
    assert generic.driver == "generic"
    assert generic.source_types == ("csv-dir", "event-dir", "visualdl-dir")
    spice = profiles.get("spice-posttrain")
    assert spice.driver == "spice"
    assert spice.source_types == ("spice-state",)
    assert driver_for("spice") is not generic
    kinds = {item["type"] for item in sources.schema()}
    assert {"csv-dir", "event-dir", "visualdl-dir", "spice-state"} <= kinds


def test_source_schema_carries_the_fields_the_wizard_renders():
    spice = next(item for item in sources.schema()
                 if item["type"] == "spice-state")
    assert spice["fields"][0]["name"] == "build_dir"
    assert sources.build({"type": "spice-state"}, "p") is None
    assert sources.build({"type": "unknown", "dir": "/x"}, "p") is None


def test_spec_aliases_keep_old_jobs_working():
    assert spec_targets({"targets": ["A", "b"]}) == ["a", "b"]
    assert spec_targets({"queue": ["A", "b"]}) == ["a", "b"]
    driver = SessionDriver("", "p", {}, {})
    assert driver.budget({"max_steps": 3}) == 3
    assert driver.budget({"max_episodes": 4}) == 4
    assert driver.budget({"max_episodes": 4, "overrides": {"a": 2}}, "a") == 2


def test_the_default_session_flow_uses_the_neutral_context():
    decision = run_graph(json.loads(session_flow()),
                         {"event": "session.done", "next_step": 2,
                          "max_steps": 2})
    assert decision["decision"] == "next_target"
    decision = run_graph(json.loads(session_flow()),
                         {"event": "session.done", "next_step": 1,
                          "max_steps": 2})
    assert decision["decision"] == "continue"


class _GenericAdapter:
    name = "fake"
    capabilities = frozenset({"push", "status", "output"})

    def __init__(self, db_path=""):
        self.db_path = db_path

    def push(self, spec):
        return "ext1"

    def status(self, external_id=""):
        return "complete"

    def output(self, external_id, pattern, dest):
        # A real trainer reports progress through the heartbeat; the fake one
        # writes the summary the driver reads at collection time.
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("update runs set summary=? where key='run-a'",
                         (json.dumps({"steps": 1}),))
        return []

    def cancel(self, external_id=""):
        return None

    def probe(self):
        return {}


def test_a_generic_job_does_not_need_a_state_directory(tmp_path):
    db_path = str(tmp_path / "m.db")
    init_sync(db_path)
    add(db_path, Org, id="o", slug="o", name="o", created_at=0)
    add(db_path, Project, id="p", org_id="o", slug="p", name="p",
        kind="generic", config="{}", created_at=0)
    add(db_path, ExecJob, id="j", project_id="p", state="queued",
        spec=json.dumps({"targets": ["run-a"], "max_steps": 1}),
        created_at=0, updated_at=0)
    runner = JobRunner(db_path, "p", "j", _GenericAdapter(db_path),
                       LocalStateStore(""), {}, {}, poll_s=0,
                       logger=lambda _: None, profile="generic")
    import asyncio
    asyncio.run(runner.run())
    row = first(db_path, select(ExecJob.state, ExecJob.error)
                .where(ExecJob.id == "j"))
    state, error = row["state"], row["error"]
    assert state == "done", error
    session = first(db_path, select(RunSession.state, RunSession.session_state))
    assert session["state"] == "complete"
    assert session["session_state"] == ""


def test_api_lists_profiles_and_sources(tmp_path):
    from fastapi.testclient import TestClient
    from spice_monitor.auth.passwords import hash_password
    from spice_monitor.server.app import create_app
    from spice_monitor.store.db import init_sync as init
    from spice_monitor.store.models import User

    db_path = str(tmp_path / "m.db")
    init(db_path)
    add(db_path, User, id="u", email="a@b", name="A", password_hash=hash_password("longenough"),
        is_admin=1, created_at=0)
    app = create_app(db_path=db_path)
    with TestClient(app) as client:
        assert client.post("/api/v1/auth/login",
                           json={"email": "a@b", "password": "longenough"}).status_code == 200
        data = client.get("/api/v1/profiles").json()["profiles"]
        assert {"generic", "spice-posttrain"} <= {p["key"] for p in data}
        spice = next(p for p in data if p["key"] == "spice-posttrain")
        assert spice["source_types"] == ["spice-state"]
        assert spice["progress"] == "episode"
        found = client.get("/api/v1/sources").json()["sources"]
        assert {"csv-dir", "event-dir", "spice-state"} <= {
            item["type"] for item in found}


def test_a_saved_harvest_flow_still_decides_a_session_done_trigger(tmp_path):
    from spice_monitor.exec.executor import JobRunner
    doc = {"nodes": [
        {"id": "t", "type": "trigger", "data": {"event": "harvest.done"}},
        {"id": "a", "type": "action",
         "data": {"action": "stop", "value": {"reason": "legacy"}}},
    ], "edges": [{"id": "e", "source": "t", "target": "a",
                  "sourceHandle": "out"}]}
    runner = JobRunner(str(tmp_path / "m.db"), "p", "j", None, None, {},
                       {"harvest.done": doc}, logger=lambda _: None)
    decision = runner._decide("session.done", {"max_steps": 2, "next_step": 1})
    assert decision["decision"] == "stop"


def test_a_generic_session_without_progress_finishes_its_target(tmp_path):
    class Silent(_GenericAdapter):
        def output(self, external_id, pattern, dest):
            return []

    db_path = str(tmp_path / "m.db")
    init_sync(db_path)
    add(db_path, Org, id="o", slug="o", name="o", created_at=0)
    add(db_path, Project, id="p", org_id="o", slug="p", name="p",
        kind="generic", config="{}", created_at=0)
    add(db_path, ExecJob, id="j", project_id="p", state="queued",
        spec=json.dumps({"targets": ["run-a"], "max_steps": 40}),
        created_at=0, updated_at=0)
    runner = JobRunner(db_path, "p", "j", Silent(db_path),
                       LocalStateStore(""), {}, {}, poll_s=0,
                       logger=lambda _: None, profile="generic")
    import asyncio
    asyncio.run(runner.run())
    row = first(db_path, select(ExecJob.state).where(ExecJob.id == "j"))
    assert row["state"] == "done"
    assert first(db_path, RunSession.__table__.select())["state"] == "complete"
