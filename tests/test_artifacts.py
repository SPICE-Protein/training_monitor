# SPDX-License-Identifier: AGPL-3.0-or-later

import os
import time

import pytest
from fastapi.testclient import TestClient

from spice_monitor.auth.passwords import hash_password
from spice_monitor.server.app import create_app
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import LlmEvalRun, User

from sync_store import add

PASSWORD = "correct horse battery"


def _seed(db_path, email, user_id):
    add(db_path, User, id=user_id, email=email, name=email,
        password_hash=hash_password(PASSWORD), is_admin=0,
        created_at=time.time())


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "a.db")
    init_sync(db_path)
    _seed(db_path, "a@b", "u1")
    app = create_app(db_path, frontend_dir=str(tmp_path / "nofront"), watch=False)
    with TestClient(app) as c:
        c.post("/api/v1/auth/login", json={"email": "a@b", "password": PASSWORD})
        org = c.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"}).json()
        project = c.post("/api/v1/projects", json={
            "org_id": org["id"], "slug": "p", "name": "P", "config": {}}).json()
        yield c, project, db_path


def _artifact(client, pid, **body):
    return client.post(f"/api/v1/projects/{pid}/artifacts", json=body)


def test_versions_are_assigned_per_name(client):
    c, project, _ = client
    pid = project["id"]
    first = _artifact(c, pid, name="encoder", kind="model", uri="s3://x/1.pt")
    second = _artifact(c, pid, name="encoder", kind="model", uri="s3://x/2.pt")
    assert first.status_code == 201 and first.json()["version"] == 1
    assert second.json()["version"] == 2
    listed = c.get(f"/api/v1/projects/{pid}/artifacts").json()["artifacts"]
    assert [(item["name"], item["version"]) for item in listed] == [
        ("encoder", 2), ("encoder", 1)]
    other = _artifact(c, pid, name="dataset")
    assert other.json()["version"] == 1


def test_explicit_duplicate_version_is_refused(client):
    c, project, _ = client
    pid = project["id"]
    assert _artifact(c, pid, name="enc", version=1).status_code == 201
    dup = _artifact(c, pid, name="enc", version=1)
    assert dup.status_code == 409


def test_run_links_split_inputs_and_outputs(client):
    c, project, _ = client
    pid = project["id"]
    run = c.post(f"/api/v1/projects/{pid}/runs", json={"key": "r1"}).json()
    data = _artifact(c, pid, name="corpus", kind="dataset", run="r1", role="input").json()
    c.post(f"/api/v1/projects/{pid}/artifacts",
           json={"name": "encoder", "kind": "model", "run": run["id"], "role": "output"})
    out = c.get(f"/api/v1/runs/{run['id']}/artifacts").json()
    assert [a["name"] for a in out["inputs"]] == ["corpus"]
    assert [a["name"] for a in out["outputs"]] == ["encoder"]
    assert data["links"][0]["run_key"] == "r1"


def test_lineage_walks_back_through_the_producing_run(client):
    c, project, _ = client
    pid = project["id"]
    c.post(f"/api/v1/projects/{pid}/runs", json={"key": "pretrain"})
    c.post(f"/api/v1/projects/{pid}/runs", json={"key": "finetune"})
    base = _artifact(c, pid, name="base", run="pretrain", role="output").json()
    tuned = _artifact(c, pid, name="tuned", run="finetune", role="output").json()
    c.post(f"/api/v1/projects/{pid}/artifacts/{base['id']}/links",
           json={"run": "finetune", "role": "input"})
    graph = c.get(f"/api/v1/projects/{pid}/artifacts/{tuned['id']}/lineage?depth=3").json()
    kinds = {(node["type"], node["label"]) for node in graph["nodes"]}
    assert ("artifact", "tuned") in kinds
    assert ("run", "finetune") in kinds
    assert ("artifact", "base") in kinds
    ids = {node["label"]: node["id"] for node in graph["nodes"]}
    pairs = {(edge["from"], edge["to"]) for edge in graph["edges"]}
    assert (ids["finetune"], tuned["id"]) in pairs
    assert (base["id"], ids["finetune"]) in pairs


def test_upload_stores_bytes_by_sha(client):
    c, project, db_path = client
    pid = project["id"]
    r = c.post(f"/api/v1/projects/{pid}/artifacts/upload?name=weights&kind=checkpoint",
               content=b"abc")
    assert r.status_code == 201, r.text
    item = r.json()
    assert item["size"] == 3 and item["uri"].startswith("blob://")
    path = os.path.join(os.path.dirname(db_path), "blobs", item["sha256"][:2],
                        item["sha256"])
    assert open(path, "rb").read() == b"abc"


def test_another_project_is_404(client):
    c, project, _ = client
    pid = project["id"]
    item = _artifact(c, pid, name="x").json()
    org = c.get("/api/v1/orgs").json()["orgs"][0]
    other = c.post("/api/v1/projects", json={
        "org_id": org["id"], "slug": "q", "name": "Q", "config": {}}).json()
    assert c.get(f"/api/v1/projects/{other['id']}/artifacts/{item['id']}").status_code == 404
    assert c.get(f"/api/v1/runs/nope/artifacts").status_code == 404


def test_ingest_token_may_register_an_artifact(client):
    c, project, _ = client
    pid = project["id"]
    made = c.post("/api/v1/auth/tokens", json={
        "name": "kernel", "scopes": ["ingest"], "project_id": pid}).json()
    bare = TestClient(c.app)
    headers = {"Authorization": f"Bearer {made['token']}"}
    r = bare.post(f"/api/v1/projects/{pid}/artifacts",
                  json={"name": "out"}, headers=headers)
    assert r.status_code == 201, r.text
    assert bare.get(f"/api/v1/projects/{pid}/artifacts", headers=headers).status_code == 404


def test_alias_moves_between_versions(client):
    c, project, _ = client
    pid = project["id"]
    first = _artifact(c, pid, name="encoder", kind="model").json()
    second = _artifact(c, pid, name="encoder", kind="model").json()
    tagged = c.put(f"/api/v1/projects/{pid}/artifacts/{first['id']}/aliases/best", json={})
    assert tagged.status_code == 200, tagged.text
    assert tagged.json()["aliases"] == ["best"]
    hit = c.get(f"/api/v1/projects/{pid}/aliases/encoder/best")
    assert hit.status_code == 200 and hit.json()["id"] == first["id"]
    c.put(f"/api/v1/projects/{pid}/artifacts/{second['id']}/aliases/best", json={})
    moved = c.get(f"/api/v1/projects/{pid}/aliases/encoder/best").json()
    assert moved["id"] == second["id"]
    listed = c.get(f"/api/v1/projects/{pid}/artifacts").json()["artifacts"]
    assert [(item["version"], item["aliases"]) for item in listed] == [
        (2, ["best"]), (1, [])]


def test_alias_is_validated_removed_and_scoped(client):
    c, project, _ = client
    pid = project["id"]
    item = _artifact(c, pid, name="encoder").json()
    bad = c.put(f"/api/v1/projects/{pid}/artifacts/{item['id']}/aliases/-bad", json={})
    assert bad.status_code == 400
    assert c.put("/api/v1/projects/nope/artifacts/x/aliases/best", json={}).status_code == 404
    assert c.put(f"/api/v1/projects/{pid}/artifacts/{item['id']}/aliases/best", json={}).status_code == 200
    assert c.request(
        "DELETE", f"/api/v1/projects/{pid}/artifacts/{item['id']}/aliases/best",
        json={}).status_code == 204
    assert c.get(f"/api/v1/projects/{pid}/aliases/encoder/best").status_code == 404


def test_alias_name_is_per_artifact_name_and_dropped_with_version(client):
    c, project, _ = client
    pid = project["id"]
    encoder = _artifact(c, pid, name="encoder").json()
    dataset = _artifact(c, pid, name="dataset").json()
    c.put(f"/api/v1/projects/{pid}/artifacts/{encoder['id']}/aliases/best", json={})
    c.put(f"/api/v1/projects/{pid}/artifacts/{dataset['id']}/aliases/best", json={})
    assert c.get(f"/api/v1/projects/{pid}/aliases/encoder/best").json()["id"] == encoder["id"]
    assert c.get(f"/api/v1/projects/{pid}/aliases/dataset/best").json()["id"] == dataset["id"]
    c.request("DELETE", f"/api/v1/projects/{pid}/artifacts/{encoder['id']}", json={})
    assert c.get(f"/api/v1/projects/{pid}/aliases/encoder/best").status_code == 404


def _second_project(c, slug="q"):
    org = c.get("/api/v1/orgs").json()["orgs"][0]
    return c.post("/api/v1/projects", json={
        "org_id": org["id"], "slug": slug, "name": slug.upper(),
        "config": {}}).json()


def test_a_run_can_consume_an_artifact_from_another_project(client):
    c, project, _ = client
    pid = project["id"]
    other = _second_project(c)
    shared = _artifact(c, other["id"], name="corpus", kind="dataset").json()
    run = c.post(f"/api/v1/projects/{pid}/runs",
                 json={"key": "consumer"}).json()
    linked = c.post(f"/api/v1/projects/{pid}/artifacts/{shared['id']}/links",
                    json={"run": "consumer", "role": "input"})
    assert linked.status_code == 201, linked.text
    data = c.get(f"/api/v1/runs/{run['id']}/artifacts").json()
    assert [(item["name"], item["project_id"]) for item in data["inputs"]] == [
        ("corpus", other["id"])]
    graph = c.get(
        f"/api/v1/projects/{other['id']}/artifacts/{shared['id']}/lineage"
    ).json()
    assert any(node["type"] == "run" and node["project_id"] == pid
               for node in graph["nodes"])
    assert any(edge["from"] == shared["id"] and edge["to"] == run["id"]
               and edge["role"] == "input" for edge in graph["edges"])


def test_cross_project_links_need_read_and_output_needs_write(client):
    c, project, db_path = client
    pid = project["id"]
    other = _second_project(c)
    shared = _artifact(c, other["id"], name="corpus", kind="dataset").json()
    c.post(f"/api/v1/projects/{pid}/runs", json={"key": "consumer"})
    _seed(db_path, "b@b", "u2")
    assert c.post(f"/api/v1/projects/{pid}/members",
                  json={"email": "b@b", "role": "editor"}).status_code == 201
    assert c.post(f"/api/v1/projects/{other['id']}/members",
                  json={"email": "b@b", "role": "viewer"}).status_code == 201
    peer = TestClient(c.app)
    peer.post("/api/v1/auth/login",
              json={"email": "b@b", "password": PASSWORD})
    allowed = peer.post(f"/api/v1/projects/{pid}/artifacts/{shared['id']}/links",
                        json={"run": "consumer", "role": "input"})
    assert allowed.status_code == 201, allowed.text
    denied = peer.post(f"/api/v1/projects/{pid}/artifacts/{shared['id']}/links",
                       json={"run": "consumer", "role": "output"})
    assert denied.status_code == 404


def test_links_into_a_project_the_reader_cannot_see_are_hidden(client):
    c, project, db_path = client
    pid = project["id"]
    other = _second_project(c)
    shared = _artifact(c, other["id"], name="corpus", kind="dataset").json()
    run = c.post(f"/api/v1/projects/{pid}/runs",
                 json={"key": "consumer"}).json()
    c.post(f"/api/v1/projects/{pid}/artifacts/{shared['id']}/links",
           json={"run": "consumer", "role": "input"})
    _seed(db_path, "b@b", "u2")
    c.post(f"/api/v1/projects/{pid}/members",
           json={"email": "b@b", "role": "viewer"})
    peer = TestClient(c.app)
    peer.post("/api/v1/auth/login",
              json={"email": "b@b", "password": PASSWORD})
    assert peer.get(f"/api/v1/runs/{run['id']}/artifacts").json()[
        "inputs"] == []
    assert peer.get(
        f"/api/v1/projects/{other['id']}/artifacts/{shared['id']}"
    ).status_code == 404


def test_promotion_moves_the_stage_behind_a_metric_gate(client):
    c, project, _ = client
    pid = project["id"]
    run = c.post(f"/api/v1/projects/{pid}/runs", json={"key": "r1"}).json()
    c.post(f"/api/v1/runs/{run['id']}/heartbeat", json={"accuracy": 0.91})
    item = _artifact(c, pid, name="encoder", kind="model", run="r1",
                     role="output").json()
    assert item["stage"] == ""

    failed = c.post(f"/api/v1/projects/{pid}/artifacts/{item['id']}/promote",
                    json={"stage": "production", "metric": "accuracy",
                          "minimum": 0.95})
    assert failed.status_code == 409
    assert "below 0.95" in failed.json()["detail"]
    assert c.get(f"/api/v1/projects/{pid}/artifacts/{item['id']}"
                 ).json()["stage"] == ""

    passed = c.post(f"/api/v1/projects/{pid}/artifacts/{item['id']}/promote",
                    json={"stage": "production", "metric": "accuracy",
                          "minimum": 0.9, "note": "beats v1"})
    assert passed.status_code == 200, passed.text
    assert passed.json()["gate"] == {"metric": "accuracy", "value": 0.91}
    fetched = c.get(f"/api/v1/projects/{pid}/artifacts/{item['id']}").json()
    assert fetched["stage"] == "production"
    listed = c.get(f"/api/v1/projects/{pid}/artifacts").json()["artifacts"]
    assert [entry["stage"] for entry in listed] == ["production"]

    bad = c.post(f"/api/v1/projects/{pid}/artifacts/{item['id']}/promote",
                 json={"stage": "shipped"})
    assert bad.status_code == 400


def test_promotion_can_require_a_finished_eval_run(client):
    c, project, db_path = client
    pid = project["id"]
    item = _artifact(c, pid, name="assistant").json()
    now = time.time()
    add(db_path, LlmEvalRun, id="e1", set_id="s1", project_id=pid,
        state="complete", n_items=3, n_scored=3, mean_score=0.42,
        created_at=now, ended_at=now)
    add(db_path, LlmEvalRun, id="e2", set_id="s1", project_id=pid,
        state="running", n_items=3, n_scored=1, mean_score=0.9,
        created_at=now)

    failed = c.post(f"/api/v1/projects/{pid}/artifacts/{item['id']}/promote",
                    json={"stage": "staging", "eval_run": "e1",
                          "min_score": 0.8})
    assert failed.status_code == 409
    assert "mean score" in failed.json()["detail"]

    unfinished = c.post(f"/api/v1/projects/{pid}/artifacts/{item['id']}/promote",
                        json={"stage": "staging", "eval_run": "e2"})
    assert unfinished.status_code == 409
    assert "not complete" in unfinished.json()["detail"]

    passed = c.post(f"/api/v1/projects/{pid}/artifacts/{item['id']}/promote",
                    json={"stage": "staging", "eval_run": "e1",
                          "min_score": 0.4})
    assert passed.status_code == 200, passed.text
    assert passed.json()["gate"]["mean_score"] == 0.42


def test_a_gate_without_a_producing_run_is_refused(client):
    c, project, _ = client
    pid = project["id"]
    item = _artifact(c, pid, name="loose").json()
    r = c.post(f"/api/v1/projects/{pid}/artifacts/{item['id']}/promote",
               json={"stage": "production", "metric": "accuracy",
                     "minimum": 0.5})
    assert r.status_code == 400
    assert "producing run" in r.json()["detail"]
