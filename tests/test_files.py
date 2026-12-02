# SPDX-License-Identifier: AGPL-3.0-or-later

import io
import os
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from spice_monitor.auth.passwords import hash_password
from spice_monitor.server.app import create_app
from spice_monitor.store import files as files_store
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import User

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
    with TestClient(app) as api:
        yield api


def _project(client) -> dict:
    client.post("/api/v1/auth/login",
                json={"email": "a@b", "password": PASSWORD})
    org = client.post("/api/v1/orgs",
                      json={"slug": "lab", "name": "Lab"}).json()
    made = client.post("/api/v1/projects", json={
        "org_id": org["id"], "slug": "exp", "name": "Exp",
        "config": {"source": {"type": "ingest"}},
    })
    assert made.status_code == 201, made.text
    return made.json()


def _upload(client, pid: str, path: str, data: bytes,
            overwrite: bool = False) -> object:
    return client.post(
        f"/api/v1/projects/{pid}/files/upload",
        files={"files": (os.path.basename(path), data,
                         "application/octet-stream")},
        data={"paths": path, "overwrite": "true" if overwrite else "false"},
    )


def test_folder_upload_rename_download_and_delete(client):
    pid = _project(client)["id"]
    empty = client.get(f"/api/v1/projects/{pid}/files")
    assert empty.status_code == 200, empty.text
    assert empty.json()["entries"] == []

    made = client.post(f"/api/v1/projects/{pid}/files/folder",
                       json={"path": "", "name": "tb"})
    assert made.status_code == 201, made.text
    assert made.json()["entry"]["kind"] == "dir"

    uploaded = _upload(client, pid, "tb/events.out.tfevents.1", b"event")
    assert uploaded.status_code == 201, uploaded.text
    listed = client.get(f"/api/v1/projects/{pid}/files?path=tb").json()
    assert [entry["name"] for entry in listed["entries"]] == [
        "events.out.tfevents.1"]
    assert listed["entries"][0]["size"] == 5

    duplicate = _upload(client, pid, "tb/events.out.tfevents.1", b"again")
    assert duplicate.status_code == 409
    replaced = _upload(client, pid, "tb/events.out.tfevents.1", b"again",
                       overwrite=True)
    assert replaced.status_code == 201

    renamed = client.post(f"/api/v1/projects/{pid}/files/rename",
                          json={"path": "tb/events.out.tfevents.1",
                                "name": "events.out.tfevents.2"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["entry"]["path"] == "tb/events.out.tfevents.2"

    got = client.get(
        f"/api/v1/projects/{pid}/files/download?path=tb/events.out.tfevents.2")
    assert got.status_code == 200
    assert got.content == b"again"

    tied = client.post(f"/api/v1/projects/{pid}/files/source",
                       json={"path": "tb", "type": "event-dir"})
    assert tied.status_code == 200, tied.text
    source = tied.json()["project"]["config"]["source"]
    assert source["type"] == "event-dir"
    assert source["dir"].endswith("/projects/" + pid + "/files/tb")

    removed = client.delete(f"/api/v1/projects/{pid}/files?path=tb",
                            headers={"Content-Type": "application/json"})
    assert removed.status_code == 200, removed.text
    assert client.get(f"/api/v1/projects/{pid}/files").json()["entries"] == []


def _multipart(fields: list[tuple[str, str]],
               uploads: list[tuple[str, bytes]]) -> tuple[bytes, str]:
    boundary = "----stm-test-boundary"
    body = b""
    for name, value in fields:
        body += (f"--{boundary}\r\n"
                 f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                 f"{value}\r\n").encode()
    for name, (filename, data) in uploads:
        body += (f"--{boundary}\r\n"
                 f'Content-Disposition: form-data; name="{name}"; '
                 f'filename="{filename}"\r\n'
                 f"Content-Type: application/octet-stream\r\n\r\n").encode()
        body += data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def test_a_folder_upload_keeps_the_tree(client):
    pid = _project(client)["id"]
    body, ctype = _multipart(
        [("paths", "run/a.csv"), ("paths", "run/nested/b.csv"),
         ("overwrite", "false")],
        [("files", ("a.csv", b"step,loss\n0,1\n")),
         ("files", ("b.csv", b"step,loss\n0,2\n"))],
    )
    made = client.post(f"/api/v1/projects/{pid}/files/upload",
                       content=body, headers={"Content-Type": ctype})
    assert made.status_code == 201, made.text
    listing = client.get(f"/api/v1/projects/{pid}/files?path=run").json()
    assert [entry["name"] for entry in listing["entries"]] == [
        "nested", "a.csv"]
    assert client.get(
        f"/api/v1/projects/{pid}/files/download?path=run/nested/b.csv"
    ).content == b"step,loss\n0,2\n"


def test_paths_cannot_leave_the_workspace(client):
    pid = _project(client)["id"]
    client.get(f"/api/v1/projects/{pid}/files")
    root = files_store.root_for(client.app.state.db_path, pid)
    outside = os.path.join(os.path.dirname(root), "outside")
    os.makedirs(outside, exist_ok=True)
    with open(os.path.join(outside, "secret"), "w",
              encoding="utf-8") as handle:
        handle.write("secret")
    os.symlink(outside, os.path.join(root, "escape"))

    assert client.get(
        f"/api/v1/projects/{pid}/files?path=../outside").status_code == 400
    assert client.get(
        f"/api/v1/projects/{pid}/files/download?path=escape/secret"
    ).status_code == 400
    assert client.delete(
        f"/api/v1/projects/{pid}/files?path=escape",
        headers={"Content-Type": "application/json"}).status_code == 400
    listing = client.get(f"/api/v1/projects/{pid}/files").json()
    assert "escape" not in [entry["name"] for entry in listing["entries"]]


def test_an_archive_is_a_zip_and_an_import_reads_the_workspace(client):
    pid = _project(client)["id"]
    export = b"""{"runs": [{"name": "r1", "history": [
        {"_step": 0, "loss": 1.0}, {"_step": 1, "loss": 0.5}]}]}"""
    uploaded = _upload(client, pid, "exports/wandb.json", export)
    assert uploaded.status_code == 201, uploaded.text

    imported = client.post(f"/api/v1/projects/{pid}/files/import",
                           json={"path": "exports/wandb.json",
                                 "importer": "wandb"})
    assert imported.status_code == 201, imported.text
    assert imported.json()["runs"] == 1
    assert imported.json()["points"] == 2

    archived = client.get(f"/api/v1/projects/{pid}/files/archive?path=exports")
    assert archived.status_code == 200
    with zipfile.ZipFile(io.BytesIO(archived.content)) as bundle:
        assert bundle.namelist() == ["exports/wandb.json"]
