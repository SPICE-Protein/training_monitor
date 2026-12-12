# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import time

import pytest
from fastapi.testclient import TestClient

from spice_monitor.auth.passwords import hash_password
from spice_monitor.exec import health as health_checks
from spice_monitor.server.app import create_app
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import ExecJob, User

from sync_store import add

PASSWORD = "correct horse battery"


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "m.db")
    init_sync(db_path)
    add(db_path, User, id="u1", email="a@b", name="A",
        password_hash=hash_password(PASSWORD), is_admin=0,
        created_at=time.time())
    app = create_app(db_path, frontend_dir=str(tmp_path / "nofront"),
                     watch=False)
    with TestClient(app) as c:
        c.post("/api/v1/auth/login", json={"email": "a@b", "password": PASSWORD})
        org = c.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"}).json()
        project = c.post("/api/v1/projects", json={
            "org_id": org["id"],
            "slug": "jax-exp",
            "name": "JAX Exp",
            "config": {
                "source": {"type": "ingest"},
                "refill": {"enabled": False, "targets": ["r1", "r2"], "max_steps": 50},
            },
        }).json()
        token = c.post("/api/v1/auth/tokens", json={
            "name": "sdk", "scopes": ["ingest"], "project_id": project["id"],
        }).json()["token"]
        yield c, project, {"Authorization": f"Bearer {token}"}, db_path


def test_ingest_logs_dedup_filter_and_stop_signal(client):
    c, project, headers, _ = client
    pid = project["id"]

    # First batch of logs (with duplicate seq=1)
    r = c.post(f"/api/v1/projects/{pid}/ingest/logs", headers=headers, json={
        "run": "r1",
        "lines": [
            {"seq": 1, "ts": 100.0, "stream": "stdout", "text": "step 1 loss=1.2"},
            {"seq": 1, "ts": 100.1, "stream": "stdout", "text": "duplicate seq"},
            {"seq": 2, "ts": 101.0, "stream": "stderr", "text": "warning: xla slow"},
        ],
    })
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert r.json()["accepted"] == 2
    assert r.json()["action"] == "continue"

    run = c.get(f"/api/v1/projects/{pid}/runs").json()["runs"][0]
    rid = run["id"]

    all_logs = c.get(f"/api/v1/runs/{rid}/logs").json()
    assert [line["seq"] for line in all_logs["lines"]] == [1, 2]
    assert all_logs["lines"][0]["text"] == "step 1 loss=1.2"

    err_only = c.get(f"/api/v1/runs/{rid}/logs?stream=stderr").json()
    assert len(err_only["lines"]) == 1
    assert err_only["lines"][0]["stream"] == "stderr"

    q_only = c.get(f"/api/v1/runs/{rid}/logs?q=loss=1.2").json()
    assert [line["seq"] for line in q_only["lines"]] == [1]

    # Request stop via API -> reflected in ingest/heartbeat & ingest/logs
    stop_res = c.post(f"/api/v1/runs/{rid}/stop", headers={"Content-Type": "application/json"})
    assert stop_res.status_code == 200, stop_res.text
    assert stop_res.json()["stop_requested"] is True

    hb = c.post(f"/api/v1/projects/{pid}/ingest/heartbeat", headers=headers, json={
        "run": "r1", "step": 10, "summary": {"phase": "training"},
    })
    assert hb.status_code == 200, hb.text
    assert hb.json()["action"] == "stop"

    more = c.post(f"/api/v1/projects/{pid}/ingest/logs", headers=headers, json={
        "run": "r1",
        "lines": [{"seq": 3, "ts": 102.0, "stream": "stdout", "text": "graceful exit"}],
    })
    assert more.status_code == 200
    assert more.json()["action"] == "stop"


def test_refill_get_patch_and_job_cancel_sets_run_stop(client):
    c, project, headers, db_path = client
    pid = project["id"]

    c.post(f"/api/v1/projects/{pid}/ingest/heartbeat", headers=headers, json={
        "run": "r1", "step": 10,
    })

    now = time.time()
    add(db_path, ExecJob, id="job1", project_id=pid,
        spec=json.dumps({"current": "r1", "queue": ["r1", "r2"]}),
        state="running", created_at=now, updated_at=now)

    got = c.get(f"/api/v1/projects/{pid}/refill")
    assert got.status_code == 200, got.text
    data = got.json()
    assert data["enabled"] is False
    assert data["targets"] == ["r1", "r2"]
    assert data["active_job"]["id"] == "job1"
    assert data["items"][0]["current"] is True
    assert data["items"][1]["current"] is False

    patched = c.patch(f"/api/v1/projects/{pid}/refill", json={
        "enabled": True, "max_steps": 120, "targets": ["r1", "r2", "r3"],
    })
    assert patched.status_code == 200, patched.text
    pdata = patched.json()
    assert pdata["enabled"] is True
    assert pdata["max_steps"] == 120
    assert pdata["targets"] == ["r1", "r2", "r3"]

    # Canceling the active job marks current run stop_requested
    cancel = c.post("/api/v1/exec/jobs/job1/actions", json={"action": "cancel"})
    assert cancel.status_code == 200, cancel.text
    hb = c.post(f"/api/v1/projects/{pid}/ingest/heartbeat", headers=headers, json={
        "run": "r1", "step": 11,
    })
    assert hb.json()["action"] == "stop"


def test_health_compiling_phase_uses_longer_stale_threshold():
    now = 100_000.0
    run_compiling = {
        "heartbeat_at": now - 40 * 60,
        "summary": {"phase": "compiling"},
    }
    # Default stale_minutes is 30, compile_stale_minutes is 60 -> not stalled at 40m
    assert health_checks.analyze(run_compiling, {}, [], [], now) == {}

    # At 65m -> stalled
    run_compiling_old = {
        "heartbeat_at": now - 65 * 60,
        "summary": {"phase": "compiling"},
    }
    found = health_checks.analyze(run_compiling_old, {}, [], [], now)
    assert "stalled" in found
