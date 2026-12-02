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
    db_path = str(tmp_path / "r.db")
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


def _report(client, pid, runs=(), panels=None):
    doc = {"runs": list(runs), "panels": panels or [
        {"id": "l", "panel": "line", "x": 0, "y": 0, "w": 12, "h": 4,
         "config": {"keys": ["loss"]}}]}
    r = client.post(f"/api/v1/projects/{pid}/reports",
                    json={"name": "weekly", "title": "Week 12", "doc": doc})
    assert r.status_code == 201, r.text
    return r.json()


def _run(client, pid, key, points):
    r = client.post(f"/api/v1/projects/{pid}/ingest/metrics", json={
        "run": key, "points": points})
    assert r.status_code == 204, r.text
    return client.get(f"/api/v1/projects/{pid}/runs").json()["runs"][0]


def test_report_roundtrip_and_versions(client):
    c, project = client
    pid = project["id"]
    report = _report(c, pid)
    assert report["version"] == 1 and report["title"] == "Week 12"
    updated = c.put(f"/api/v1/projects/{pid}/reports/{report['id']}", json={
        "name": "weekly", "title": "Week 13",
        "doc": {"runs": [], "panels": []}}).json()
    assert updated["version"] == 2 and updated["title"] == "Week 13"
    listed = c.get(f"/api/v1/projects/{pid}/reports").json()["reports"]
    assert [item["id"] for item in listed] == [report["id"]]


def test_publish_freezes_data_and_serves_it_anonymously(client):
    c, project = client
    pid = project["id"]
    run = _run(c, pid, "r1", [{"key": "loss", "step": 1, "value": 4.0},
                              {"key": "loss", "step": 2, "value": 3.0}])
    report = _report(c, pid, runs=[run["id"]])
    pub = c.post(f"/api/v1/projects/{pid}/reports/{report['id']}/publish",
                 json={})
    assert pub.status_code == 200, pub.text
    token = pub.json()["token"]

    anon = TestClient(c.app)
    got = anon.get(f"/api/v1/public/reports/{token}")
    assert got.status_code == 200
    body = got.json()
    assert body["project"]["slug"] == "p"
    data = body["report"]["doc"]["data"]
    assert data["runs"][0]["key"] == "r1"
    assert [point[1] for point in data["runs"][0]["series"]["loss"]] == [4.0, 3.0]
    assert anon.get("/api/v1/projects").status_code == 401


def test_snapshot_keeps_published_numbers_after_the_run_moves(client):
    c, project = client
    pid = project["id"]
    run = _run(c, pid, "r1", [{"key": "loss", "step": 1, "value": 4.0}])
    report = _report(c, pid, runs=[run["id"]])
    token = c.post(f"/api/v1/projects/{pid}/reports/{report['id']}/publish",
                   json={}).json()["token"]
    c.post(f"/api/v1/projects/{pid}/ingest/metrics", json={
        "run": "r1", "points": [{"key": "loss", "step": 2, "value": 1.0}]})
    body = TestClient(c.app).get(f"/api/v1/public/reports/{token}").json()
    series = body["report"]["doc"]["data"]["runs"][0]["series"]["loss"]
    assert [point[1] for point in series] == [4.0]


def test_unpublish_and_republish_revoke_the_old_link(client):
    c, project = client
    pid = project["id"]
    report = _report(c, pid)
    first = c.post(f"/api/v1/projects/{pid}/reports/{report['id']}/publish",
                   json={}).json()["token"]
    second = c.post(f"/api/v1/projects/{pid}/reports/{report['id']}/publish",
                    json={}).json()["token"]
    anon = TestClient(c.app)
    assert first != second
    assert anon.get(f"/api/v1/public/reports/{first}").status_code == 404
    assert anon.get(f"/api/v1/public/reports/{second}").status_code == 200
    c.post(f"/api/v1/projects/{pid}/reports/{report['id']}/unpublish", json={})
    assert anon.get(f"/api/v1/public/reports/{second}").status_code == 404


def test_expired_link_is_gone(client):
    c, project = client
    pid = project["id"]
    report = _report(c, pid)
    token = c.post(f"/api/v1/projects/{pid}/reports/{report['id']}/publish",
                   json={"expires_days": 0.00001}).json()["token"]
    time.sleep(1.2)
    assert TestClient(c.app).get(f"/api/v1/public/reports/{token}").status_code == 404


def test_report_is_scoped_to_its_project(client):
    c, project = client
    pid = project["id"]
    report = _report(c, pid)
    org = c.get("/api/v1/orgs").json()["orgs"][0]
    other = c.post("/api/v1/projects", json={
        "org_id": org["id"], "slug": "q", "name": "Q", "config": {}}).json()
    assert c.get(f"/api/v1/projects/{other['id']}/reports/{report['id']}").status_code == 404
    assert c.post(f"/api/v1/projects/{other['id']}/reports/{report['id']}/publish",
                  json={}).status_code == 404


def test_preview_returns_data_without_publishing(client):
    c, project = client
    pid = project["id"]
    run = _run(c, pid, "r1", [{"key": "loss", "step": 1, "value": 2.0}])
    report = _report(c, pid, runs=[run["id"]])
    preview = c.get(f"/api/v1/projects/{pid}/reports/{report['id']}/preview")
    assert preview.status_code == 200
    assert preview.json()["doc"]["data"]["runs"][0]["key"] == "r1"
    assert not c.get(f"/api/v1/projects/{pid}/reports/{report['id']}").json()["published"]

def test_export_is_one_standalone_html_file(client):
    c, project = client
    pid = project["id"]
    run = _run(c, pid, "r1", [{"key": "loss", "step": 1, "value": 4.0},
                              {"key": "loss", "step": 2, "value": 3.0}])
    panels = [
        {"id": "l", "panel": "line", "x": 0, "y": 0, "w": 12, "h": 4,
         "config": {"keys": ["loss"]}},
        {"id": "t", "panel": "markdown", "x": 0, "y": 4, "w": 12, "h": 2,
         "config": {"text": "<script>alert(1)</script>"}},
    ]
    report = _report(c, pid, runs=[run["id"]], panels=panels)
    got = c.get(f"/api/v1/projects/{pid}/reports/{report['id']}/export")
    assert got.status_code == 200, got.text
    assert got.headers["content-type"].startswith("text/html")
    assert "attachment" in got.headers["content-disposition"]
    body = got.text
    assert "Week 12" in body
    assert "<polyline" in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<script>" not in body
    assert 'src="http' not in body


def test_export_inlines_uploaded_images(client):
    c, project = client
    pid = project["id"]
    run = _run(c, pid, "r1", [{"key": "loss", "step": 1, "value": 1.0}])
    token = c.post("/api/v1/auth/tokens", json={
        "name": "k", "scopes": ["ingest"], "project_id": pid}).json()["token"]
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 24
    bare = TestClient(c.app)
    up = bare.post(
        f"/api/v1/projects/{pid}/ingest/media?run=r1&key=figure&step=1",
        content=png,
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "image/png"})
    assert up.status_code == 201, up.text
    report = _report(c, pid, runs=[run["id"]], panels=[
        {"id": "f", "panel": "media", "x": 0, "y": 0, "w": 6, "h": 3,
         "config": {"key": "figure"}}])
    body = c.get(
        f"/api/v1/projects/{pid}/reports/{report['id']}/export").text
    assert "data:image/png;base64," in body


def test_published_report_exports_without_login(client):
    c, project = client
    pid = project["id"]
    run = _run(c, pid, "r1", [{"key": "loss", "step": 1, "value": 4.0}])
    report = _report(c, pid, runs=[run["id"]])
    token = c.post(f"/api/v1/projects/{pid}/reports/{report['id']}/publish",
                   json={}).json()["token"]
    anon = TestClient(c.app)
    got = anon.get(f"/api/v1/public/reports/{token}/export")
    assert got.status_code == 200, got.text
    assert "Week 12" in got.text and "<polyline" in got.text
    assert anon.get("/api/v1/public/reports/nope/export").status_code == 404
