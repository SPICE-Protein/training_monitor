# SPDX-License-Identifier: AGPL-3.0-or-later

"""Artifact storage backends, URI routing and the admin settings route."""

import os
import time

import pytest
from fastapi.testclient import TestClient

from spice_monitor.auth.passwords import hash_password
from spice_monitor.server.app import create_app
from spice_monitor.store import storage
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import User

from sync_store import add

PASSWORD = "correct horse battery"


def _seed(db_path: str, email: str, user_id: str, admin: int = 0):
    add(db_path, User, id=user_id, email=email, name=email.split("@")[0],
        password_hash=hash_password(PASSWORD), is_admin=admin,
        created_at=time.time())


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "m.db")
    init_sync(db_path)
    _seed(db_path, "a@b", "u1")
    _seed(db_path, "root@x", "root", admin=1)
    app = create_app(db_path, frontend_dir=str(tmp_path / "nofront"),
                     watch=False)
    with TestClient(app) as c:
        yield c


def _login(client, email="a@b"):
    r = client.post("/api/v1/auth/login",
                    json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text


def _project(client) -> dict:
    _login(client)
    org = client.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"}).json()
    r = client.post("/api/v1/projects", json={
        "org_id": org["id"], "slug": "posttrain", "name": "Posttrain",
        "config": {"source": {"type": "ingest", "build_dir": "/nowhere"}},
    })
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------------------------ local
def test_the_local_backend_stores_one_copy_per_digest(tmp_path):
    backend = storage.Local(str(tmp_path / "m.db"))
    first = tmp_path / "a"
    second = tmp_path / "b"
    first.write_bytes(b"same")
    second.write_bytes(b"same")
    backend.put_file(str(first), "abcd")
    backend.put_file(str(second), "abcd")
    assert backend.uri("abcd") == "blob://abcd"
    assert not second.exists()
    assert open(backend.local_file("abcd"), "rb").read() == b"same"
    backend.delete("abcd")
    assert backend.local_file("abcd") is None


def test_an_artifact_upload_downloads_through_the_same_uri(client):
    project = _project(client)
    pid = project["id"]
    r = client.post(
        f"/api/v1/projects/{pid}/artifacts/upload?name=ckpt&kind=model",
        content=b"weights", headers={"Content-Type": "application/octet-stream"})
    assert r.status_code == 201, r.text
    item = r.json()
    assert item["uri"].startswith("blob://")

    got = client.get(f"/api/v1/projects/{pid}/artifacts/{item['id']}/download")
    assert got.status_code == 200
    assert got.content == b"weights"
    assert "attachment" in got.headers["content-disposition"]


def test_the_ui_is_told_that_local_cannot_sign_an_upload(client):
    project = _project(client)
    pid = project["id"]
    info = client.get(f"/api/v1/projects/{pid}/artifacts/storage").json()
    assert info["backend"] == "local" and info["direct"] is False
    assert info["chunk_size"] == 16 << 20
    r = client.post(f"/api/v1/projects/{pid}/artifacts/presign",
                    json={"filename": "ckpt.bin"})
    assert r.status_code == 409


def test_a_chunked_upload_assembles_and_registers(client):
    project = _project(client)
    pid = project["id"]
    base = f"/api/v1/projects/{pid}/artifacts"
    start = client.post(f"{base}/uploads", json={
        "filename": "big.bin", "mime": "application/octet-stream", "size": 7})
    assert start.status_code == 201, start.text
    upload_id = start.json()["id"]

    first = client.put(f"{base}/uploads/{upload_id}?offset=0", content=b"abc",
                       headers={"Content-Type": "application/octet-stream"})
    assert first.status_code == 200 and first.json()["received"] == 3
    wrong = client.put(f"{base}/uploads/{upload_id}?offset=2", content=b"x",
                       headers={"Content-Type": "application/octet-stream"})
    assert wrong.status_code == 409 and wrong.json()["detail"]["received"] == 3
    second = client.put(f"{base}/uploads/{upload_id}?offset=3", content=b"defg",
                        headers={"Content-Type": "application/octet-stream"})
    assert second.status_code == 200 and second.json()["received"] == 7
    status = client.get(f"{base}/uploads/{upload_id}").json()
    assert status["received"] == 7

    done = client.post(f"{base}/uploads/{upload_id}/finish", json={
        "name": "big", "kind": "file",
        "meta": {"mime": "application/octet-stream"}})
    assert done.status_code == 201, done.text
    item = done.json()
    assert item["size"] == 7 and item["uri"].startswith("blob://")
    assert client.get(
        f"{base}/{item['id']}/download").content == b"abcdefg"
    assert client.get(f"{base}/uploads/{upload_id}").status_code == 404


def test_a_chunked_upload_can_be_abandoned(client):
    project = _project(client)
    pid = project["id"]
    base = f"/api/v1/projects/{pid}/artifacts"
    upload_id = client.post(f"{base}/uploads", json={
        "filename": "x", "size": 1}).json()["id"]
    assert client.delete(f"{base}/uploads/{upload_id}").status_code == 204
    assert client.get(f"{base}/uploads/{upload_id}").status_code == 404


def test_an_announced_size_that_does_not_match_is_refused(client):
    project = _project(client)
    pid = project["id"]
    base = f"/api/v1/projects/{pid}/artifacts"
    upload_id = client.post(f"{base}/uploads", json={
        "filename": "short", "size": 5}).json()["id"]
    client.put(f"{base}/uploads/{upload_id}?offset=0", content=b"abc",
               headers={"Content-Type": "application/octet-stream"})
    r = client.post(f"{base}/uploads/{upload_id}/finish",
                    json={"name": "short"})
    assert r.status_code == 409


# --------------------------------------------------------------- settings
def test_the_admin_saves_a_backend_and_never_reads_the_secret_back(client):
    _login(client, "root@x")
    r = client.put("/api/v1/admin/storage", json={
        "backend": "s3",
        "s3": {"bucket": "lab", "prefix": "artifacts/",
               "endpoint": "https://r2.example", "access_key": "AK",
               "secret_key": "not-returned", "path_style": True},
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["backend"] == "s3"
    assert body["s3"]["has_credentials"] is True
    assert "not-returned" not in r.text and "AK" not in r.text
    again = client.get("/api/v1/admin/storage").json()
    assert again["s3"]["bucket"] == "lab"
    assert "secret_key" not in again["s3"]


def test_a_backend_without_its_required_fields_is_refused(client):
    _login(client, "root@x")
    r = client.put("/api/v1/admin/storage", json={"backend": "s3"})
    assert r.status_code == 400 and "bucket" in r.text
    r = client.put("/api/v1/admin/storage", json={
        "backend": "s3", "s3": {"bucket": "b", "access_key": "only-one"}})
    assert r.status_code == 400
    r = client.put("/api/v1/admin/storage", json={"backend": "hf"})
    assert r.status_code == 400 and "repository" in r.text


def test_the_test_route_writes_and_removes_a_probe(client):
    _login(client, "root@x")
    client.put("/api/v1/admin/storage", json={"backend": "local"})
    r = client.post("/api/v1/admin/storage/test", json={})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True and r.json()["wrote"] is True


def test_storage_settings_are_admin_only(client):
    _login(client)
    assert client.get("/api/v1/admin/storage").status_code == 403


class _FakeS3:
    """Enough of an S3 backend to exercise the API without boto3."""

    name = "s3"
    scheme = "s3"
    can_presign = True

    def __init__(self):
        self.files = {}
        self.presigned = []

    def put_file(self, path, key):
        with open(path, "rb") as handle:
            self.files[key] = handle.read()

    def uri(self, key):
        return f"s3://lab/{key}"

    def presign_put(self, key, mime="", expires=3600):
        return storage.UploadTarget(
            url=f"https://bucket.example/{key}", headers={"Content-Type": mime},
            expires_at=time.time() + expires)

    def presign_get(self, key, expires=3600):
        return f"https://bucket.example/get/{key}"

    def local_file(self, key):
        return None


def test_a_remote_backend_stores_and_redirects(client, monkeypatch):
    project = _project(client)
    pid = project["id"]
    backend = _FakeS3()
    monkeypatch.setattr(storage, "build", lambda config, db_path: backend)
    monkeypatch.setattr(storage, "resolve",
                        lambda uri, config, db_path: (backend, uri.split("/", 3)[3]))

    r = client.post(
        f"/api/v1/projects/{pid}/artifacts/upload?name=ckpt",
        content=b"weights", headers={"Content-Type": "model/octet-stream"})
    assert r.status_code == 201, r.text
    item = r.json()
    assert item["uri"].startswith("s3://lab/")
    assert item["meta"]["backend"] == "s3"
    assert b"weights" in backend.files.values()

    got = client.get(f"/api/v1/projects/{pid}/artifacts/{item['id']}/download",
                     follow_redirects=False)
    assert got.status_code == 302
    assert got.headers["location"].startswith("https://bucket.example/get/")

    info = client.get(f"/api/v1/projects/{pid}/artifacts/storage").json()
    assert info["backend"] == "s3" and info["direct"] is True

    signed = client.post(f"/api/v1/projects/{pid}/artifacts/presign",
                         json={"filename": "../../ckpt.bin",
                               "mime": "application/octet-stream"})
    assert signed.status_code == 201, signed.text
    body = signed.json()
    assert "/ckpt.bin" in body["upload"]["url"]
    assert ".." not in body["upload"]["url"].split("/")[-1]


def test_the_s3_backend_prefixes_keys_and_signs_both_directions():
    class FakeClient:
        def __init__(self):
            self.params = []

        def upload_file(self, path, bucket, key):
            self.uploaded = (path, bucket, key)

        def generate_presigned_url(self, operation, Params, ExpiresIn):
            self.params.append((operation, Params, ExpiresIn))
            return f"https://signed/{operation}/{Params['Key']}"

    backend = storage.S3Storage({
        "bucket": "lab", "prefix": "artifacts/", "region": "auto",
        "endpoint": "https://r2.example"})
    fake = FakeClient()
    backend._client_obj = fake
    assert backend.uri("ab/sha") == "s3://lab/artifacts/ab/sha"
    target = backend.presign_put("ab/sha", "application/octet-stream")
    assert target.headers == {"Content-Type": "application/octet-stream"}
    assert target.url == "https://signed/put_object/artifacts/ab/sha"
    assert backend.presign_get("ab/sha").endswith("/artifacts/ab/sha")
    assert fake.params[0][1]["ContentType"] == "application/octet-stream"


# ------------------------------------------------------------------- URIs
def test_an_s3_uri_keeps_its_bucket_when_the_default_changes(tmp_path):
    backend, key = storage.resolve(
        "s3://old-bucket/artifacts/ab/sha",
        {"s3": {"bucket": "new-bucket", "prefix": "artifacts/"}},
        str(tmp_path / "m.db"))
    assert backend.bucket == "old-bucket"
    assert key == "artifacts/ab/sha"


def test_a_hugging_face_uri_keeps_its_repository_and_path(tmp_path):
    backend, key = storage.resolve(
        "hf://datasets/org/checks/artifacts/ab/sha",
        {"hf": {"repo_id": "someone/else"}}, str(tmp_path / "m.db"))
    assert backend.repo_type == "dataset"
    assert backend.repo_id == "org/checks"
    assert key == "artifacts/ab/sha"


def test_an_unknown_scheme_is_refused(tmp_path):
    with pytest.raises(storage.StorageError, match="unsupported"):
        storage.resolve("ftp://x/y", {}, str(tmp_path / "m.db"))


def test_the_public_settings_redact_both_secrets():
    view = storage.public({
        "backend": "hf",
        "s3": {"bucket": "b", "access_key": "a", "secret_key": "s"},
        "hf": {"repo_id": "org/r", "token": "hf_secret"}})
    assert "s" not in view["s3"].values()
    assert "hf_secret" not in view["hf"].values()
    assert view["hf"]["has_token"] is True


def test_building_an_unknown_backend_names_the_choice(tmp_path):
    with pytest.raises(storage.StorageError, match="unknown storage backend"):
        storage.build({"backend": "drive"}, str(tmp_path / "m.db"))


def test_content_keys_share_one_layout():
    assert storage.content_key("abcdef") == "ab/abcdef"
    assert storage.safe_name("../../etc/passwd") == "passwd"
