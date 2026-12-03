# SPDX-License-Identifier: AGPL-3.0-or-later

import os
import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from spice_monitor.auth.passwords import hash_password
from spice_monitor.exec import git_workspace
from spice_monitor.server.app import create_app
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import User

from sync_store import add

PASSWORD = "correct horse battery"


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def _commit(repo, message, name="train.py", content="print(1)\n"):
    (repo / name).write_text(content)
    _git(repo, "add", name)
    _git(repo, "-c", "user.name=Test", "-c", "user.email=t@example.org",
         "commit", "-m", message)


@pytest.fixture()
def origin(tmp_path):
    repo = tmp_path / "origin"
    repo.mkdir()
    _git(repo, "init")
    _commit(repo, "first", content="print('v1')\n")
    return repo


def test_urls_and_branches_are_checked():
    assert git_workspace.repository_url("https://example.org/lab/x.git")
    assert git_workspace.repository_url("git@github.com:lab/x.git")
    assert git_workspace.repository_url("ssh://git@example.org/lab/x.git")
    for bad in ("", "file:///tmp/x", "http://example.org/x",
                "https://user:pass@example.org/x", "-oops"):
        with pytest.raises(git_workspace.SyncError):
            git_workspace.repository_url(bad)
    assert git_workspace.repository_branch("main")
    for bad in ("-x", "a..b", "main.lock", "x y"):
        with pytest.raises(git_workspace.SyncError):
            git_workspace.repository_branch(bad)


def test_directory_comes_from_the_url_and_cannot_escape(tmp_path):
    assert git_workspace.repository_directory(
        "", "git@github.com:lab/trainer.git") == "trainer"
    assert git_workspace.repository_directory(
        "code/trainer", "https://example.org/x") == "code/trainer"
    for bad in ("..", "../x", "/abs", ".git", "a/.git"):
        with pytest.raises((git_workspace.SyncError, ValueError)):
            git_workspace.repository_directory(bad, "https://example.org/x")


def test_clone_then_fast_forward(origin, tmp_path, monkeypatch):
    monkeypatch.setattr(git_workspace, "repository_url", lambda value: value)
    root = tmp_path / "workspace"
    first = git_workspace.sync_workspace(
        str(root), str(origin), "", "checkout")
    assert first["action"] == "cloned"
    assert (root / "checkout" / "train.py").read_text() == "print('v1')\n"

    _commit(origin, "second", content="print('v2')\n")
    second = git_workspace.sync_workspace(
        str(root), str(origin), "", "checkout")
    assert second["action"] == "pulled"
    assert (root / "checkout" / "train.py").read_text() == "print('v2')\n"


def test_a_dirty_checkout_is_not_overwritten(origin, tmp_path, monkeypatch):
    monkeypatch.setattr(git_workspace, "repository_url", lambda value: value)
    root = tmp_path / "workspace"
    git_workspace.sync_workspace(str(root), str(origin), "", "checkout")
    (root / "checkout" / "train.py").write_text("local edit\n")
    _commit(origin, "second", content="print('v2')\n")
    with pytest.raises(git_workspace.SyncError, match="local changes"):
        git_workspace.sync_workspace(str(root), str(origin), "", "checkout")
    assert (root / "checkout" / "train.py").read_text() == "local edit\n"


def test_symlinks_are_written_as_plain_files(origin, tmp_path, monkeypatch):
    os.symlink("train.py", origin / "link.py")
    _git(origin, "add", "link.py")
    _git(origin, "-c", "user.name=Test", "-c", "user.email=t@example.org",
         "commit", "-m", "link")
    monkeypatch.setattr(git_workspace, "repository_url", lambda value: value)
    root = tmp_path / "workspace"
    git_workspace.sync_workspace(str(root), str(origin), "", "checkout")
    linked = root / "checkout" / "link.py"
    assert linked.exists() and not linked.is_symlink()
    assert linked.read_text() == "train.py"


def test_a_non_empty_folder_is_refused(origin, tmp_path, monkeypatch):
    monkeypatch.setattr(git_workspace, "repository_url", lambda value: value)
    target = tmp_path / "workspace" / "checkout"
    target.mkdir(parents=True)
    (target / "notes.txt").write_text("keep me\n")
    with pytest.raises(git_workspace.SyncError, match="not empty"):
        git_workspace.sync_workspace(
            str(tmp_path / "workspace"), str(origin), "", "checkout")
    assert (target / "notes.txt").read_text() == "keep me\n"


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "g.db")
    init_sync(db_path)
    add(db_path, User, id="u1", email="a@b", name="A",
        password_hash=hash_password(PASSWORD), is_admin=0,
        created_at=time.time())
    app = create_app(db_path, frontend_dir=str(tmp_path / "nofront"),
                     watch=False)
    with TestClient(app) as c:
        c.post("/api/v1/auth/login", json={"email": "a@b",
                                           "password": PASSWORD})
        org = c.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"}).json()
        project = c.post("/api/v1/projects", json={
            "org_id": org["id"], "slug": "p", "name": "P",
            "config": {}}).json()
        yield c, project, db_path


def test_api_sync_requires_a_safe_url(client):
    c, project, _ = client
    pid = project["id"]
    bad = c.post(f"/api/v1/projects/{pid}/git/sync",
                 json={"url": "file:///tmp/x"})
    assert bad.status_code == 400
    assert "https://" in bad.json()["detail"]
    branch = c.post(f"/api/v1/projects/{pid}/git/sync",
                    json={"url": "https://example.org/lab/x.git",
                          "branch": "a..b"})
    assert branch.status_code == 400


def test_api_starts_a_background_sync_and_exposes_the_key(client, monkeypatch):
    monkeypatch.setattr(
        git_workspace, "sync_workspace",
        lambda *args, **kwargs: {"action": "cloned", "directory": "trainer",
                                 "commit": "a" * 40, "branch": "main"})
    c, project, db_path = client
    pid = project["id"]
    first = c.get(f"/api/v1/projects/{pid}/git").json()
    assert first["repo"] is None
    assert first["public_key"].startswith("ssh-ed25519 ")

    started = c.post(f"/api/v1/projects/{pid}/git/sync", json={
        "url": "https://example.org/lab/trainer.git",
        "branch": "main"})
    assert started.status_code == 202, started.text
    assert started.json()["repo"]["state"] == "syncing"

    repo = None
    for _ in range(50):
        repo = c.get(f"/api/v1/projects/{pid}/git").json()["repo"]
        if repo and repo["state"] == "ready":
            break
        time.sleep(0.02)
    assert repo["state"] == "ready"
    assert repo["commit"] == "a" * 40
    assert repo["directory"] == "trainer"

    removed = c.request("DELETE", f"/api/v1/projects/{pid}/git", json={})
    assert removed.status_code == 204
    assert c.get(f"/api/v1/projects/{pid}/git").json()["repo"] is None
