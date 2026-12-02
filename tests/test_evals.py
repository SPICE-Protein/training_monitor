# SPDX-License-Identifier: AGPL-3.0-or-later

import sys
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
    db_path = str(tmp_path / "e.db")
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


CONTAINS = """
import json, sys
payload = json.load(sys.stdin)
item = payload["item"]
expected = (item.get("expected") or "").lower()
score = 1.0 if expected and expected in item["input"].lower() else 0.2
print(json.dumps({"output": item["input"].upper(), "score": score,
                  "comment": "rubric:" + payload["rubric"]}))
"""

BROKEN = "import sys\nprint('not json')\n"


def _wire(c, pid, tmp_path, body):
    script = tmp_path / ("eval.py" if body is CONTAINS else "broken.py")
    script.write_text(body)
    patched = c.patch(f"/api/v1/projects/{pid}", json={
        "config": {"eval": {"command": f"{sys.executable} {script}",
                            "rubric": "exact match"}}})
    assert patched.status_code == 200, patched.text


def _set(c, pid, name="smoke", items=None):
    if items is None:
        items = [
            {"input": "capital of France is Paris", "expected": "Paris"},
            {"input": "two plus two is four", "expected": "four"},
            {"input": "colour of the sky", "expected": "green"},
        ]
    return c.post(f"/api/v1/projects/{pid}/llm/eval-sets", json={
        "name": name, "description": "three short items", "items": items})


def test_a_run_scores_every_item_and_aggregates(client, tmp_path):
    c, project = client
    pid = project["id"]
    _wire(c, pid, tmp_path, CONTAINS)
    made = _set(c, pid)
    assert made.status_code == 201, made.text
    item = made.json()
    assert [entry["index_no"] for entry in item["items"]] == [0, 1, 2]
    run = c.post(f"/api/v1/llm/eval-sets/{item['id']}/runs",
                 json={"threshold": 0.5})
    assert run.status_code == 201, run.text
    body = run.json()
    assert body["state"] == "complete"
    assert body["n_items"] == 3 and body["n_scored"] == 3
    assert body["mean_score"] == pytest.approx((1.0 + 1.0 + 0.2) / 3)
    assert body["pass_rate"] == pytest.approx(2 / 3)
    assert [row["score"] for row in body["results"]] == [1.0, 1.0, 0.2]
    assert body["results"][0]["passed"] == 1
    assert body["results"][2]["passed"] == 0
    listed = c.get(f"/api/v1/projects/{pid}/llm/eval-sets").json()["sets"]
    assert listed[0]["n_items"] == 3
    assert listed[0]["last_run"]["state"] == "complete"


def test_a_broken_command_stops_after_three_failures(client, tmp_path):
    c, project = client
    pid = project["id"]
    _wire(c, pid, tmp_path, BROKEN)
    item = _set(c, pid, name="broken", items=[
        {"input": f"item {index}"} for index in range(5)]).json()
    run = c.post(f"/api/v1/llm/eval-sets/{item['id']}/runs", json={})
    body = run.json()
    assert body["state"] == "failed"
    assert body["n_scored"] == 0 and body["mean_score"] is None
    assert len(body["results"]) == 3
    assert all("did not return JSON" in row["comment"]
               for row in body["results"])
    assert "stopped after 3" in body["error"]


def test_sets_are_validated_and_can_be_deleted(client, tmp_path):
    c, project = client
    pid = project["id"]
    _wire(c, pid, tmp_path, CONTAINS)
    assert _set(c, pid, name="empty", items=[]).status_code == 400
    assert _set(c, pid, name="noinput",
                items=[{"expected": "x"}]).status_code == 400
    made = _set(c, pid, name="keep").json()
    assert _set(c, pid, name="keep").status_code == 400
    assert c.post(f"/api/v1/llm/eval-sets/{made['id']}/runs",
                  json={"limit": 1}).json()["n_items"] == 1
    assert c.request("DELETE",
                     f"/api/v1/llm/eval-sets/{made['id']}",
                     json={}).status_code == 204
    assert c.get(f"/api/v1/llm/eval-sets/{made['id']}").status_code == 404
    assert c.get(f"/api/v1/projects/{pid}/llm/eval-sets").json()["sets"] == []


def test_a_run_without_a_command_is_refused(client, tmp_path):
    c, project = client
    pid = project["id"]
    made = _set(c, pid).json()
    refused = c.post(f"/api/v1/llm/eval-sets/{made['id']}/runs", json={})
    assert refused.status_code == 400
    assert "eval command" in refused.json()["detail"]