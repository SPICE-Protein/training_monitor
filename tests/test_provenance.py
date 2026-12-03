# SPDX-License-Identifier: AGPL-3.0-or-later

import os
import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from spice_monitor.auth.passwords import hash_password
from spice_monitor.client import spice_track
from spice_monitor.server.app import create_app
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import User

from sync_store import add

PASSWORD = "correct horse battery"


def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True,
                   capture_output=True, text=True)


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "p.db")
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
            "org_id": org["id"], "slug": "p", "name": "P", "config": {}}).json()
        yield c, project


def test_provenance_records_commit_branch_and_dirty_state(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    (repo / "train.py").write_text("print('hi')\n")
    _git(repo, "add", "train.py")
    _git(repo, "-c", "user.name=Test", "-c", "user.email=t@example.org",
         "commit", "-m", "start")
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()

    found = spice_track.collect_provenance(str(repo))
    assert found["git_commit"] == head
    assert found["git_dirty"] is False
    assert os.path.realpath(found["git_root"]) == os.path.realpath(repo)
    assert found["host"] and found["python"] and found["platform"]
    assert found["command"]

    (repo / "train.py").write_text("print('changed')\n")
    assert spice_track.collect_provenance(str(repo))["git_dirty"] is True


def test_the_recorded_command_redacts_secret_flags():
    text = spice_track.command_line(
        ["train.py", "--token", "spice_abc", "--api-key=xyz",
         "--lr=3e-4", "--run", "r1"])
    assert "spice_abc" not in text and "xyz" not in text
    assert "--token ***" in text
    assert "--api-key=***" in text
    assert "--lr=3e-4" in text and "r1" in text


def test_a_directory_without_git_still_gets_the_host(tmp_path):
    found = spice_track.collect_provenance(str(tmp_path))
    assert "git_commit" not in found
    assert found["host"] and found["python"]


def test_project_series_carries_the_commit_for_compare(client):
    c, project = client
    pid = project["id"]
    old = c.post(f"/api/v1/projects/{pid}/runs", json={
        "key": "old",
        "config": {"provenance": {"git_commit": "a" * 40,
                                  "git_dirty": False}}}).json()
    dirty = c.post(f"/api/v1/projects/{pid}/runs", json={
        "key": "dirty",
        "config": {"provenance": {"git_commit": "b" * 40,
                                  "git_dirty": True}}}).json()
    out = c.get(f"/api/v1/projects/{pid}/series"
                f"?runs={old['id']},{dirty['id']}")
    assert out.status_code == 200, out.text
    rows = out.json()["runs"]
    assert [(row["key"], row["git_commit"], row["git_dirty"])
            for row in rows] == [
        ("old", "a" * 40, False), ("dirty", "b" * 40, True)]
