# SPDX-License-Identifier: AGPL-3.0-or-later

import time

import pytest
from fastapi.testclient import TestClient

from spice_monitor.auth.passwords import hash_password
from spice_monitor.exec import placement
from spice_monitor.server.app import create_app
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import User

from sync_store import add

PASSWORD = "correct horse battery"


def _config(**over):
    config = {
        "adapter": "kaggle",
        "exec": {"max_hours": 10.5},
        "placements": [
            {"adapter": "kaggle", "label": "kaggle-cheap", "cost_per_hour": 0.0,
             "capacity": 2, "queue": 4, "max_hours": 10.5},
            {"adapter": "slurm", "label": "lab-gpu", "cost_per_hour": 1.5,
             "capacity": 4, "queue": 0, "max_hours": 24},
            {"adapter": "local", "label": "workstation", "cost_per_hour": 0.2,
             "capacity": 1, "queue": 0},
        ],
    }
    config.update(over)
    return config


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "p.db")
    init_sync(db_path)
    add(db_path, User, id="u1", email="a@b", name="A",
        password_hash=hash_password(PASSWORD), is_admin=0,
        created_at=time.time())
    app = create_app(db_path, frontend_dir=str(tmp_path / "nofront"), watch=False)
    with TestClient(app) as c:
        c.post("/api/v1/auth/login", json={"email": "a@b", "password": PASSWORD})
        org = c.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"}).json()
        project = c.post("/api/v1/projects", json={
            "org_id": org["id"], "slug": "p", "name": "P",
            "config": _config()}).json()
        yield c, project


def test_ranked_puts_the_least_loaded_first():
    rows = placement.ranked(_config(), hours=4)
    assert [row["label"] for row in rows] == [
        "workstation", "lab-gpu", "kaggle-cheap"]
    # Four queued sessions over two slots is two session-lengths of waiting.
    assert rows[-1]["wait_hours"] == 8.0
    assert placement.choose(_config(), hours=4)["label"] == "workstation"


def test_budget_and_capability_narrow_the_choice():
    rows = placement.ranked(_config(), hours=4, budget=1.0)
    assert {row["label"] for row in rows if row["eligible"]} == {
        "workstation", "kaggle-cheap"}
    assert "budget" in next(row["reason"] for row in rows
                            if row["label"] == "lab-gpu")
    assert placement.choose(_config(), hours=4, budget=1.0)["label"] == "workstation"
    chosen = placement.choose(_config(), need={"state"}, hours=4)
    assert chosen["adapter"] == "kaggle"
    assert chosen["label"] == "kaggle-cheap"


def test_a_session_longer_than_every_limit_has_no_choice():
    assert placement.choose(_config(), hours=40, budget=1.0) is None


def test_resolve_keeps_projects_without_placements_on_their_adapter():
    assert placement.resolve({"adapter": "slurm"}) is None
    assert placement.resolve(_config(), need={"push"}, hours=4)["label"] == "workstation"
    assert placement.resolve(_config(), need={"state"}, hours=4)["label"] == "kaggle-cheap"


def test_a_project_without_placements_falls_back_to_its_adapter():
    rows = placement.ranked({"adapter": "slurm", "exec": {"max_hours": 6}})
    assert len(rows) == 1
    assert rows[0]["adapter"] == "slurm"
    assert rows[0]["capabilities"] == ["cancel", "logs", "output", "push", "status"]
    assert rows[0]["max_hours"] == 6
    assert placement.choose({"adapter": "none", "exec": {}}) is None


def test_the_api_reports_every_candidate_and_the_choice(client):
    c, project = client
    pid = project["id"]
    out = c.get(f"/api/v1/projects/{pid}/placements?hours=4").json()
    assert out["chosen"]["label"] == "workstation"
    assert len(out["candidates"]) == 3
    picked = c.post(f"/api/v1/projects/{pid}/placements/choose",
                    json={"need": ["state"], "hours": 4, "budget": 20})
    assert picked.status_code == 200
    assert picked.json()["chosen"]["adapter"] == "kaggle"


def test_the_api_returns_409_when_nothing_is_eligible(client):
    c, project = client
    r = c.post(f"/api/v1/projects/{project['id']}/placements/choose",
               json={"need": ["cancel"], "hours": 1, "budget": 0.01})
    assert r.status_code == 409


def test_a_token_bound_to_another_project_is_404(client):
    c, project = client
    pid = project["id"]
    made = c.post("/api/v1/auth/tokens", json={
        "name": "kernel", "scopes": ["ingest"], "project_id": pid}).json()
    org = c.get("/api/v1/orgs").json()["orgs"][0]
    other = c.post("/api/v1/projects", json={
        "org_id": org["id"], "slug": "q", "name": "Q", "config": {}}).json()
    bare = TestClient(c.app)
    headers = {"Authorization": f"Bearer {made['token']}"}
    assert bare.get(f"/api/v1/projects/{other['id']}/placements",
                    headers=headers).status_code == 404