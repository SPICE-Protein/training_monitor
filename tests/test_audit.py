# SPDX-License-Identifier: AGPL-3.0-or-later

import time

import pytest
from fastapi.testclient import TestClient

from spice_monitor.auth.passwords import hash_password
from spice_monitor.server.app import create_app
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import User

from sync_store import add

PASSWORD = "correct horse battery"


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "a.db")
    init_sync(db_path)
    now = time.time()
    add(db_path, User, id="admin", email="root@lab", name="Root",
        password_hash=hash_password(PASSWORD), is_admin=1, created_at=now)
    add(db_path, User, id="member", email="kid@lab", name="Kid",
        password_hash=hash_password(PASSWORD), is_admin=0, created_at=now)
    app = create_app(db_path, frontend_dir=str(tmp_path / "nofront"), watch=False)
    with TestClient(app) as c:
        c.post("/api/v1/auth/login", json={"email": "root@lab", "password": PASSWORD})
        org = c.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"}).json()
        project = c.post("/api/v1/projects", json={
            "org_id": org["id"], "slug": "p", "name": "P", "config": {}}).json()
        yield c, org, project


def _events(c, **params):
    query = "&".join(f"{key}={value}" for key, value in params.items())
    r = c.get(f"/api/v1/admin/audit?{query}")
    assert r.status_code == 200, r.text
    return r.json()["events"]


def test_successful_login_and_project_creation_are_recorded(client):
    c, org, project = client
    actions = [event["action"] for event in _events(c)]
    assert "auth.login" in actions
    assert "org.create" in actions
    assert "project.create" in actions
    created = _events(c, action="project.create")[0]
    assert created["target"] == project["id"]
    assert created["user_email"] == "root@lab"
    assert '"slug":"p"' in created["detail"]


def test_a_wrong_password_leaves_a_failed_event(client):
    c, _, _ = client
    bare = TestClient(c.app)
    assert bare.post("/api/v1/auth/login", json={
        "email": "kid@lab", "password": "wrong"}).status_code == 401
    failed = _events(c, action="auth.login_failed")[0]
    assert failed["target"] == "kid@lab"
    assert failed["user_id"] == "member"


def test_tokens_members_and_updates_are_recorded(client):
    c, org, project = client
    pid = project["id"]
    token = c.post("/api/v1/auth/tokens", json={"name": "kernel"}).json()
    c.delete(f"/api/v1/auth/tokens/{token['id']}", headers={"Content-Type": "application/json"})
    c.post(f"/api/v1/orgs/{org['id']}/members",
           json={"email": "kid@lab", "role": "member"})
    c.delete(f"/api/v1/orgs/{org['id']}/members/member", headers={"Content-Type": "application/json"})
    c.patch(f"/api/v1/projects/{pid}", json={"name": "Renamed"})
    actions = [event["action"] for event in _events(c)]
    for action in ("token.create", "token.revoke", "org.member_add",
                   "org.member_remove", "project.update"):
        assert action in actions
    update = _events(c, action="project.update")[0]
    assert '"name":"Renamed"' in update["detail"]


def test_only_an_administrator_reads_the_trail(client):
    c, _, _ = client
    bare = TestClient(c.app)
    assert bare.post("/api/v1/auth/login", json={
        "email": "kid@lab", "password": PASSWORD}).status_code == 200
    assert bare.get("/api/v1/admin/audit").status_code == 403
    assert bare.get("/api/v1/admin/audit").json()["detail"] == "administrator access required"


def test_logout_closes_the_session_and_writes_an_event(client):
    c, _, _ = client
    assert c.post("/api/v1/auth/logout", json={}).status_code == 200
    assert c.post("/api/v1/auth/login", json={
        "email": "root@lab", "password": PASSWORD}).status_code == 200
    assert "auth.logout" in [event["action"] for event in _events(c)]