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
    path = str(tmp_path / "l.db")
    init_sync(path)
    add(path, User, id="u", email="a@b", name="A",
        password_hash=hash_password(PASSWORD), is_admin=0,
        created_at=time.time())
    app = create_app(path, frontend_dir=str(tmp_path / "nf"), watch=False)
    with TestClient(app) as c:
        c.post("/api/v1/auth/login", json={"email": "a@b", "password": PASSWORD})
        org = c.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"}).json()
        project = c.post("/api/v1/projects", json={
            "org_id": org["id"], "slug": "p", "name": "P", "config": {}}).json()
        yield c, project


def _spans():
    return {"spans": [
        {"trace_id": "t1", "span_id": "s1", "name": "answer",
         "model": "claude", "started_at": 100, "ended_at": 102,
         "input_tokens": 30, "output_tokens": 10, "cost": 0.002},
        {"trace_id": "t1", "span_id": "s2", "parent_id": "s1",
         "name": "lookup", "kind": "tool", "started_at": 101, "ended_at": 101.5},
        {"trace_id": "t2", "span_id": "s3", "name": "answer",
         "model": "tiny", "started_at": 200, "ended_at": 201,
         "status": "error", "cost": 0.001},
    ]}


def test_spans_roll_up_into_traces_and_can_be_scored(client):
    c, project = client
    pid = project["id"]
    made = c.post(f"/api/v1/projects/{pid}/llm/spans", json=_spans())
    assert made.status_code == 201 and made.json()["spans"] == 3
    traces = c.get(f"/api/v1/projects/{pid}/llm/traces").json()["traces"]
    assert [row["trace_id"] for row in traces] == ["t2", "t1"]
    first = next(row for row in traces if row["trace_id"] == "t1")
    assert first["spans"] == 2
    assert first["input_tokens"] == 30 and first["output_tokens"] == 10
    assert first["duration"] == 2
    detail = c.get(f"/api/v1/projects/{pid}/llm/traces/t1").json()
    assert [span["span_id"] for span in detail["spans"]] == ["s1", "s2"]
    scored = c.post(f"/api/v1/projects/{pid}/llm/traces/t1/scores",
                    json={"score": 4.5, "span_id": "s1", "comment": "good"})
    assert scored.status_code == 201
    traces = c.get(f"/api/v1/projects/{pid}/llm/traces").json()["traces"]
    first = next(row for row in traces if row["trace_id"] == "t1")
    assert first["scores"] == 1 and first["avg_score"] == 4.5


def test_a_resend_updates_a_span_instead_of_duplicating_it(client):
    c, project = client
    pid = project["id"]
    c.post(f"/api/v1/projects/{pid}/llm/spans", json=_spans())
    again = _spans()
    again["spans"][0]["status"] = "error"
    c.post(f"/api/v1/projects/{pid}/llm/spans", json=again)
    detail = c.get(f"/api/v1/projects/{pid}/llm/traces/t1").json()
    assert len(detail["spans"]) == 2
    assert detail["spans"][0]["status"] == "error"


def test_bad_spans_and_unknown_traces_are_refused(client):
    c, project = client
    pid = project["id"]
    assert c.post(f"/api/v1/projects/{pid}/llm/spans",
                  json={"spans": [{"name": "x"}]}).status_code == 400
    assert c.get(f"/api/v1/projects/{pid}/llm/traces/nope").status_code == 404
    assert c.post(f"/api/v1/projects/{pid}/llm/traces/nope/scores",
                  json={"score": 1}).status_code == 404

def _judge_project(client, command):
    c, project = client
    pid = project["id"]
    patched = c.patch(f"/api/v1/projects/{pid}", json={
        "config": {"judge": {"command": command, "rubric": "is it right"}}})
    assert patched.status_code == 200, patched.text
    return c, pid


def test_judge_command_scores_a_trace(client, tmp_path):
    import shlex
    import sys

    c, project = client
    pid = project["id"]
    script = tmp_path / "judge.py"
    script.write_text(
        "import json, sys\n"
        "data = json.load(sys.stdin)\n"
        "print(json.dumps([\n"
        "    {'score': 0.5, 'comment': data['rubric']},\n"
        "    {'score': 1, 'span_id': 's1', 'comment': 'tool ok'},\n"
        "]))\n")
    command = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"
    _judge_project((c, project), command)
    c.post(f"/api/v1/projects/{pid}/llm/spans", json=_spans())
    out = c.post(f"/api/v1/projects/{pid}/llm/traces/t1/judge", json={})
    assert out.status_code == 201, out.text
    scores = out.json()["scores"]
    assert [item["score"] for item in scores] == [0.5, 1.0]
    assert scores[0]["span_id"] == "" and scores[1]["span_id"] == "s1"
    traces = c.get(f"/api/v1/projects/{pid}/llm/traces").json()["traces"]
    first = next(row for row in traces if row["trace_id"] == "t1")
    assert first["scores"] == 2 and first["avg_score"] == 0.75


def test_judge_reports_bad_output_and_missing_command(client, tmp_path):
    import shlex
    import sys

    c, project = client
    pid = project["id"]
    c.post(f"/api/v1/projects/{pid}/llm/spans", json=_spans())
    missing = c.post(f"/api/v1/projects/{pid}/llm/traces/t1/judge", json={})
    assert missing.status_code == 400
    script = tmp_path / "bad.py"
    script.write_text("print('not json')\n")
    command = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"
    _judge_project((c, project), command)
    bad = c.post(f"/api/v1/projects/{pid}/llm/traces/t1/judge", json={})
    assert bad.status_code == 400 and "JSON" in bad.json()["detail"]
