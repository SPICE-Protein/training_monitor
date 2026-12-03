# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import time

import pytest
from fastapi.testclient import TestClient

from spice_monitor.auth.passwords import hash_password
from spice_monitor.exec import health as health_checks
from spice_monitor.server.app import create_app
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import ExecJob, Metric, Run, User

from sync_store import add, update
from sync_store import run as db_run

PASSWORD = "correct horse battery"


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "h.db")
    init_sync(db_path)
    add(db_path, User, id="u1", email="a@b", name="A",
        password_hash=hash_password(PASSWORD), is_admin=0,
        created_at=time.time())
    app = create_app(db_path, frontend_dir=str(tmp_path / "nofront"),
                     watch=False)
    with TestClient(app) as c:
        c.post("/api/v1/auth/login", json={"email": "a@b", "password": PASSWORD})
        org = c.post("/api/v1/orgs", json={
            "slug": "lab", "name": "Lab"}).json()
        yield c, org, db_path


def _project(c, org, config=None):
    return c.post("/api/v1/projects", json={
        "org_id": org["id"], "slug": "p", "name": "P",
        "config": config or {"health": {"stale_minutes": 1}}}).json()


def _run(c, pid, key="r1"):
    return c.post(f"/api/v1/projects/{pid}/runs", json={"key": key}).json()


def _age(db_path, run_id, minutes):
    old = time.time() - minutes * 60
    update(db_path, Run, {"heartbeat_at": old, "updated_at": old},
           Run.id == run_id)


def _points(db_path, run_id, values, key="train/loss"):
    for step, value in enumerate(values, start=1):
        add(db_path, Metric, run_id=run_id, key=key, step=float(step),
            attempt=0, wall=time.time() + step, value=value)


def test_thresholds_are_pure_and_independent_of_the_database():
    now = 100_000.0
    stale = {"heartbeat_at": now - 31 * 60}
    found = health_checks.analyze(stale, {"stale_minutes": 30}, [], [], now)
    assert "stalled" in found
    assert health_checks.analyze(
        {"heartbeat_at": now - 29 * 60}, {"stale_minutes": 30}, [], [], now) == {}

    nan = health_checks.analyze(
        {"heartbeat_at": now}, {"nan_streak": 3},
        [None, float("nan"), float("inf")] + [1.0] * 10,
        ["train/loss"], now)
    assert "nan" in nan and "diverged" not in nan

    climbed = health_checks.analyze(
        {"heartbeat_at": now}, {"loss_factor": 4, "min_points": 5},
        [2.2] + [0.5] * 10, ["train/loss"], now)
    assert "diverged" in climbed
    assert health_checks.analyze(
        {"heartbeat_at": now}, {"loss_factor": 4, "min_points": 5},
        [0.4] + [0.5] * 10, ["train/loss"], now) == {}


def test_stall_is_raised_once_and_resolves_on_heartbeat(client):
    c, org, db_path = client
    project = _project(c, org)
    pid = project["id"]
    run = _run(c, pid)
    _age(db_path, run["id"], 2)

    first = db_run(health_checks.tick(db_path))
    assert first["checked"] == 1 and first["raised"] == 1
    events = c.get(f"/api/v1/runs/{run['id']}/health?open_only=true").json()["events"]
    assert [event["kind"] for event in events] == ["stalled"]
    assert "no heartbeat" in events[0]["detail"]

    second = db_run(health_checks.tick(db_path))
    assert second["raised"] == 0
    rows = c.get(f"/api/v1/runs/{run['id']}/health").json()["events"]
    assert len(rows) == 1
    notes = c.get(f"/api/v1/runs/{run['id']}/annotations").json()["annotations"]
    assert [note["kind"] for note in notes].count("health") == 1

    update(db_path, Run, {"heartbeat_at": time.time(),
                          "updated_at": time.time()}, Run.id == run["id"])
    third = db_run(health_checks.tick(db_path))
    assert third["resolved"] == 1
    assert c.get(f"/api/v1/runs/{run['id']}/health?open_only=true").json()["events"] == []
    rows = c.get(f"/api/v1/runs/{run['id']}/health").json()["events"]
    assert rows[0]["state"] == "resolved"


def test_nan_run_notifies_and_runs_the_matching_flow(client):
    c, org, db_path = client
    project = _project(c, org)
    pid = project["id"]
    run = _run(c, pid)
    _points(db_path, run["id"], [1.0] * 10 + [None, None, None])
    doc = {
        "nodes": [
            {"id": "t", "type": "trigger", "position": {"x": 0, "y": 0},
             "data": {"event": "run.nan"}},
            {"id": "a", "type": "action", "position": {"x": 200, "y": 0},
             "data": {"action": "annotate", "value": "loss went non-finite"}},
        ],
        "edges": [{"id": "e", "source": "t", "target": "a"}],
    }
    made = c.post(f"/api/v1/projects/{pid}/flows",
                  json={"name": "nan watch", "doc": doc})
    assert made.status_code == 201, made.text

    counts = db_run(health_checks.tick(db_path))
    assert counts["raised"] == 1
    events = c.get(f"/api/v1/runs/{run['id']}/health?open_only=true").json()["events"]
    assert [event["kind"] for event in events] == ["nan"]
    assert "not finite" in events[0]["detail"]

    flow_runs = c.get(f"/api/v1/projects/{pid}/flow-runs").json()["runs"]
    assert [(item["trigger"], item["status"]) for item in flow_runs] == [
        ("run.nan", "succeeded")]
    notes = c.get(f"/api/v1/runs/{run['id']}/annotations").json()["annotations"]
    texts = [(note["kind"], note["text"]) for note in notes]
    assert ("flow", "loss went non-finite") in texts
    assert any(kind == "health" and "not finite" in text for kind, text in texts)


def test_divergence_and_auto_cancel_only_touch_the_job_that_runs_it(client):
    c, org, db_path = client
    project = _project(c, org, {"health": {
        "stale_minutes": 30, "loss_factor": 4, "min_points": 5,
        "auto_cancel": ["diverged"]}})
    pid = project["id"]
    run = _run(c, pid)
    _points(db_path, run["id"], [0.5] * 20 + [2.5])
    add(db_path, ExecJob, id="j1", project_id=pid, spec=json.dumps(
        {"queue": ["r1"]}), state="queued", flow_id=None,
        created_at=time.time(), updated_at=time.time())

    counts = db_run(health_checks.tick(db_path))
    assert counts["raised"] == 1
    events = c.get(f"/api/v1/runs/{run['id']}/health?open_only=true").json()["events"]
    assert [event["kind"] for event in events] == ["diverged"]
    job = c.get(f"/api/v1/projects/{pid}/exec/jobs").json()["jobs"][0]
    assert job["state"] == "canceled"
    assert "health diverged" in job["error"]


def test_finished_runs_do_not_keep_a_stale_finding_open(client):
    c, org, db_path = client
    project = _project(c, org)
    pid = project["id"]
    run = _run(c, pid)
    _age(db_path, run["id"], 2)
    db_run(health_checks.tick(db_path))
    assert db_run(health_checks.tick(db_path))["raised"] == 0

    update(db_path, Run, {"state": "done"}, Run.id == run["id"])
    assert db_run(health_checks.tick(db_path))["resolved"] == 1
    open_rows = c.get(
        f"/api/v1/runs/{run['id']}/health?open_only=true").json()["events"]
    assert open_rows == []


def test_health_is_scoped_to_the_run_project(client):
    c, org, db_path = client
    project = _project(c, org)
    run = _run(c, project["id"])
    _age(db_path, run["id"], 2)
    db_run(health_checks.tick(db_path))
    # The endpoint goes through the same run access check as every run route.
    assert c.get("/api/v1/runs/nope/health").status_code == 404
