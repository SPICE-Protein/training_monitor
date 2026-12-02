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
    db_path = str(tmp_path / "sh.db")
    init_sync(db_path)
    for user_id, email in (("u1", "a@b"), ("u2", "c@d"), ("u3", "admin@b")):
        add(db_path, User, id=user_id, email=email, name=user_id.upper(),
            password_hash=hash_password(PASSWORD),
            is_admin=1 if user_id == "u3" else 0, created_at=time.time())
    app = create_app(db_path, frontend_dir=str(tmp_path / "nofront"), watch=False)
    with TestClient(app) as c:
        login(c, "a@b")
        org = c.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"}).json()
        project = c.post("/api/v1/projects", json={
            "org_id": org["id"], "slug": "p", "name": "P", "config": {}}).json()
        assert c.post(f"/api/v1/projects/{project['id']}/ingest/heartbeat",
                      json={"run": "r1", "data": {"score": 1}}).status_code == 204
        run = c.get(f"/api/v1/projects/{project['id']}/runs").json()["runs"][0]
        yield c, project, run


def login(c, email):
    made = c.post("/api/v1/auth/login", json={"email": email,
                                              "password": PASSWORD})
    assert made.status_code == 200, made.text


def test_a_grant_opens_one_run_and_nothing_else(client):
    c, project, run = client
    pid, rid = project["id"], run["id"]
    made = c.post(f"/api/v1/projects/{pid}/artifacts", json={
        "name": "weights", "kind": "file", "run": "r1"}).json()
    login(c, "c@d")
    assert c.get(f"/api/v1/runs/{rid}").status_code == 404
    assert c.get(f"/api/v1/projects/{pid}/runs").status_code == 404
    assert c.get("/api/v1/shared/runs").json()["runs"] == []
    login(c, "a@b")
    shared = c.post(f"/api/v1/runs/{rid}/shares", json={"email": "c@d"})
    assert shared.status_code == 201, shared.text
    assert shared.json()["email"] == "c@d"
    login(c, "c@d")
    run_view = c.get(f"/api/v1/runs/{rid}")
    assert run_view.status_code == 200, run_view.text
    assert run_view.json()["run"]["key"] == "r1"
    assert c.get(f"/api/v1/runs/{rid}/metrics").status_code == 200
    assert c.get(f"/api/v1/runs/{rid}/annotations").status_code == 200
    assert c.get(f"/api/v1/runs/{rid}/tables").status_code == 200
    shared_list = c.get("/api/v1/shared/runs").json()["runs"]
    assert [(row["key"], row["project_slug"]) for row in shared_list] == [("r1", "p")]
    # A grant is read-only, and it stops at the run.
    assert c.post(f"/api/v1/runs/{rid}/metrics",
                  json={"points": []}).status_code == 404
    assert c.get(f"/api/v1/runs/{rid}/shares").status_code == 404
    assert c.get(f"/api/v1/projects/{pid}/runs").status_code == 404
    assert c.get(f"/api/v1/projects/{pid}/artifacts").status_code == 404
    hidden = c.get(f"/api/v1/runs/{rid}/artifacts")
    assert hidden.status_code == 200  # the route reads the run, but ...
    assert hidden.json()["outputs"] == []  # ... project artifacts stay hidden
    # Back on the owner account the run still shows its artifact.
    login(c, "a@b")
    owned = c.get(f"/api/v1/runs/{rid}/artifacts").json()
    assert [item["id"] for item in owned["outputs"]] == [made["id"]]


def test_shares_are_listed_and_revoked(client):
    c, project, run = client
    rid = run["id"]
    assert c.get(f"/api/v1/runs/{rid}/shares").json()["shares"] == []
    assert c.post(f"/api/v1/runs/{rid}/shares",
                  json={"email": "c@d"}).status_code == 201
    assert c.post(f"/api/v1/runs/{rid}/shares",
                  json={"email": "c@d"}).status_code == 400
    listed = c.get(f"/api/v1/runs/{rid}/shares").json()["shares"]
    assert [row["email"] for row in listed] == ["c@d"]
    assert c.request("DELETE", f"/api/v1/runs/{rid}/shares/u2",
                     json={}).status_code == 204
    assert c.get(f"/api/v1/runs/{rid}/shares").json()["shares"] == []
    login(c, "c@d")
    assert c.get(f"/api/v1/runs/{rid}").status_code == 404
    assert c.get("/api/v1/shared/runs").json()["runs"] == []


def test_a_grant_is_refused_for_people_who_already_have_access(client):
    c, project, run = client
    rid = run["id"]
    assert c.post(f"/api/v1/runs/{rid}/shares",
                  json={"email": "a@b"}).status_code == 400
    assert c.post(f"/api/v1/runs/{rid}/shares",
                  json={"email": "admin@b"}).status_code == 400
    missing = c.post(f"/api/v1/runs/{rid}/shares", json={"email": "no@b"})
    assert missing.status_code == 404
    assert c.post(f"/api/v1/runs/{rid}/shares",
                  json={"email": "  "}).status_code == 400

def test_a_project_bound_token_cannot_enumerate_or_open_a_grant(client):
    c, project, run = client
    rid = run["id"]
    assert c.post(f"/api/v1/runs/{rid}/shares",
                  json={"email": "c@d"}).status_code == 201
    org = c.get("/api/v1/orgs").json()["orgs"][0]
    other = c.post("/api/v1/projects", json={
        "org_id": org["id"], "slug": "q", "name": "Q", "config": {}}).json()
    assert c.post(f"/api/v1/projects/{other['id']}/members",
                  json={"email": "c@d", "role": "viewer"}).status_code == 201
    login(c, "c@d")
    made = c.post("/api/v1/auth/tokens", json={
        "name": "bound", "project_id": other["id"], "scopes": ["read"]})
    assert made.status_code == 201, made.text
    headers = {"Authorization": f"Bearer {made.json()['token']}"}
    assert c.get("/api/v1/shared/runs", headers=headers).json()["runs"] == []
    assert c.get(f"/api/v1/runs/{rid}", headers=headers).status_code == 404
