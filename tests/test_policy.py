# SPDX-License-Identifier: AGPL-3.0-or-later

import time

import pytest
from fastapi.testclient import TestClient

from spice_monitor.auth.passwords import hash_password
from spice_monitor.exec import policy
from spice_monitor.server.app import create_app
from spice_monitor.store.db import connect, init_sync
from spice_monitor.store.models import ExecJob, Run, RunSession, User

from sync_store import add, run as run_async

PASSWORD = "correct horse battery"


def test_backoff_is_exponential_and_capped():
    loaded = policy.load({"policy": {"backoff_base_s": 60, "backoff_max_s": 300}})
    assert policy.backoff_seconds(0, loaded) == 0
    assert policy.backoff_seconds(1, loaded) == 60
    assert policy.backoff_seconds(3, loaded) == 240
    assert policy.backoff_seconds(9, loaded) == 300


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "p.db")
    init_sync(db_path)
    add(db_path, User, id="u", email="a@b", name="A",
        password_hash=hash_password(PASSWORD), is_admin=0, created_at=time.time())
    app = create_app(db_path, frontend_dir=str(tmp_path / "nf"), watch=False)
    with TestClient(app) as c:
        c.post("/api/v1/auth/login", json={"email": "a@b", "password": PASSWORD})
        org = c.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"}).json()
        project = c.post("/api/v1/projects", json={
            "org_id": org["id"], "slug": "p", "name": "P",
            "config": {"policy": {"max_concurrent": 1,
                                  "max_sessions_per_hour": 2}}}).json()
        yield c, project, db_path


def _session(db_path, project_id, started):
    run_id = f"run-{started}"
    add(db_path, Run, id=run_id, project_id=project_id, key=run_id, name="r",
        created_at=0, updated_at=0)
    add(db_path, RunSession, id=f"s-{started}", run_id=run_id, adapter="fake",
        state="complete", started_at=started)


def test_quota_and_concurrency_refuse_new_work(client):
    c, project, db_path = client
    pid = project["id"]
    _session(db_path, pid, time.time() - 60)
    _session(db_path, pid, time.time() - 120)
    out = c.post(f"/api/v1/projects/{pid}/policy/admit",
                 json={"failures": 2}).json()
    assert out["allowed"] is False
    assert "hourly" in out["reason"]
    assert out["backoff_seconds"] == 120
    body = c.get(f"/api/v1/projects/{pid}/policy").json()
    assert body["state"]["sessions_last_hour"] == 2


def test_a_queued_job_blocks_the_concurrency_slot(client):
    c, project, db_path = client
    pid = project["id"]
    add(db_path, ExecJob, id="j", project_id=pid, spec="{}", state="queued",
        created_at=0, updated_at=0)
    out = c.post(f"/api/v1/projects/{pid}/policy/admit", json={}).json()
    assert out["allowed"] is False
    assert "concurrency" in out["reason"]


def test_a_runner_does_not_count_itself_as_a_competing_job(client):
    c, project, db_path = client
    pid = project["id"]
    add(db_path, ExecJob, id="self", project_id=pid, spec="{}", state="running",
        created_at=0, updated_at=0)

    async def go():
        async with connect(db_path) as conn:
            return await policy.admit(conn, pid,
                                      policy.Policy(max_concurrent=1),
                                      exclude_job="self")

    allowed, reason, _ = run_async(go())
    assert allowed is True and reason == ""