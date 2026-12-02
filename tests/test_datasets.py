# SPDX-License-Identifier: AGPL-3.0-or-later

import hashlib
import time

import pytest
from fastapi.testclient import TestClient

from spice_monitor.auth.passwords import hash_password
from spice_monitor.server.app import create_app
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import User

from sync_store import add

PASSWORD = "correct horse battery"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "d.db")
    init_sync(db_path)
    add(db_path, User, id="u1", email="a@b", name="A",
        password_hash=hash_password(PASSWORD), is_admin=0,
        created_at=time.time())
    app = create_app(db_path, frontend_dir=str(tmp_path / "nofront"), watch=False)
    with TestClient(app) as c:
        c.post("/api/v1/auth/login", json={"email": "a@b", "password": PASSWORD})
        org = c.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"}).json()
        project = c.post("/api/v1/projects", json={
            "org_id": org["id"], "slug": "p", "name": "P", "config": {}}).json()
        yield c, project


def _dataset(c, pid, name="corpus"):
    r = c.post(f"/api/v1/projects/{pid}/datasets", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


def _version(c, pid, did, manifest, note=""):
    return c.post(f"/api/v1/projects/{pid}/datasets/{did}/versions",
                  json={"manifest": manifest, "note": note})


def test_versions_dedupe_and_diff_exactly(client):
    c, project = client
    pid = project["id"]
    ds = _dataset(c, pid)
    first = _version(c, pid, ds["id"], [
        {"path": "a.pdb", "sha256": sha("a"), "size": 1},
        {"path": "b.pdb", "sha256": sha("b"), "size": 2}])
    assert first.status_code == 201 and first.json()["version"]["version"] == 1
    same = _version(c, pid, ds["id"], [
        {"path": "b.pdb", "sha256": sha("b"), "size": 2},
        {"path": "a.pdb", "sha256": sha("a"), "size": 1}])
    assert same.status_code == 200
    assert same.json()["created"] is False
    assert same.json()["version"]["version"] == 1

    _version(c, pid, ds["id"], [
        {"path": "a.pdb", "sha256": sha("a2"), "size": 1},
        {"path": "c.pdb", "sha256": sha("c"), "size": 3}])
    got = c.get(f"/api/v1/projects/{pid}/datasets/{ds['id']}").json()
    assert [v["version"] for v in got["versions"]] == [2, 1]
    diff = c.get(f"/api/v1/projects/{pid}/datasets/{ds['id']}/diff?old=1&new=2").json()
    assert [row["path"] for row in diff["added"]] == ["c.pdb"]
    assert [row["path"] for row in diff["removed"]] == ["b.pdb"]
    assert [row["path"] for row in diff["changed"]] == ["a.pdb"]
    assert diff["counts"] == {"added": 1, "removed": 1, "changed": 1}


def test_manifest_rejects_bad_rows(client):
    c, project = client
    pid = project["id"]
    ds = _dataset(c, pid)
    assert _version(c, pid, ds["id"], [{"path": "a", "sha256": "nope"}]).status_code == 400
    assert _version(c, pid, ds["id"], [{"path": "", "sha256": sha("a")}]).status_code == 400
    assert _version(c, pid, ds["id"], [
        {"path": "a", "sha256": sha("a")},
        {"path": "a", "sha256": sha("b")}]).status_code == 400


def test_listing_shows_latest_and_version_count(client):
    c, project = client
    pid = project["id"]
    ds = _dataset(c, pid, "proteins")
    _version(c, pid, ds["id"], [{"path": "a", "sha256": sha("a")}])
    _version(c, pid, ds["id"], [{"path": "b", "sha256": sha("b")}])
    listed = c.get(f"/api/v1/projects/{pid}/datasets").json()["datasets"]
    assert len(listed) == 1
    assert listed[0]["n_versions"] == 2 and listed[0]["latest"]["version"] == 2
    assert "versions" not in listed[0]


def test_ingest_token_can_register_a_version(client):
    c, project = client
    pid = project["id"]
    ds = _dataset(c, pid)
    made = c.post("/api/v1/auth/tokens", json={
        "name": "kernel", "scopes": ["ingest"], "project_id": pid}).json()
    headers = {"Authorization": f"Bearer {made['token']}"}
    r = TestClient(c.app).post(
        f"/api/v1/projects/{pid}/datasets/{ds['id']}/versions",
        json={"manifest": [{"path": "a", "sha256": sha("a")}]}, headers=headers)
    assert r.status_code == 201, r.text
    assert r.json()["created"] is True


def test_dataset_is_scoped_to_its_project(client):
    c, project = client
    pid = project["id"]
    ds = _dataset(c, pid)
    org = c.get("/api/v1/orgs").json()["orgs"][0]
    other = c.post("/api/v1/projects", json={
        "org_id": org["id"], "slug": "q", "name": "Q", "config": {}}).json()
    assert c.get(f"/api/v1/projects/{other['id']}/datasets/{ds['id']}").status_code == 404
    assert c.post(f"/api/v1/projects/{other['id']}/datasets/{ds['id']}/versions",
                  json={"manifest": []}).status_code == 404
