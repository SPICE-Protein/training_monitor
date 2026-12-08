# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from spice_monitor.adapters import registry
from spice_monitor.adapters.base import AdapterError
from spice_monitor.auth.passwords import hash_password
from spice_monitor.server.app import create_app
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import ExecJob, FlowRun, RunTable, User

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
    _seed(db_path, "c@d", "u2")
    _seed(db_path, "root@x", "root", admin=1)
    app = create_app(db_path, frontend_dir=str(tmp_path / "nofront"), watch=False)
    with TestClient(app) as c:
        yield c


def _login(client, email="a@b"):
    r = client.post("/api/v1/auth/login",
                    json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return r


def _project(client):
    _login(client)
    org = client.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"}).json()
    r = client.post("/api/v1/projects", json={
        "org_id": org["id"], "slug": "posttrain", "name": "Posttrain",
        "config": {"source": {"type": "spice-state", "build_dir": "/nowhere"}},
    })
    assert r.status_code == 201, r.text
    return r.json()


def test_anonymous_is_rejected_and_login_sets_a_cookie(client):
    assert client.get("/api/v1/projects").status_code == 401
    _login(client)
    me = client.get("/api/v1/auth/me").json()
    assert me["user"]["email"] == "a@b"


def test_login_is_rate_limited(client):
    for _ in range(10):
        client.post("/api/v1/auth/login",
                    json={"email": "a@b", "password": "nope"})
    r = client.post("/api/v1/auth/login", json={"email": "a@b", "password": PASSWORD})
    assert r.status_code == 429


def test_a_new_project_gets_the_default_flows(client):
    made = _project(client)
    flows = client.get(f"/api/v1/projects/{made['id']}/flows").json()["flows"]
    assert {f["name"] for f in flows} == {"session", "failed"}


def test_a_recorded_flow_run_replays_to_the_same_decision(client):
    project = _project(client)
    pid = project["id"]
    flows = client.get(f"/api/v1/projects/{pid}/flows").json()["flows"]
    flow = next(f for f in flows if f["name"] == "session")
    ctx = {"event": "session.done", "next_step": 4, "max_steps": 10,
           "failures": 0, "target": "1hyq"}
    decision = client.post(f"/api/v1/projects/{pid}/flows/{flow['id']}/dry-run",
                           json={"ctx": ctx}).json()["decision"]
    add(client.app.state.db_path, FlowRun, id="fr", flow_id=flow["id"],
        project_id=pid, trigger="session.done", ctx=json.dumps(ctx),
        result=json.dumps(decision), status="complete", started_at=0,
        ended_at=1)
    got = client.get("/api/v1/flow-runs/fr").json()
    assert got["ctx"]["next_step"] == 4
    replay = client.post("/api/v1/flow-runs/fr/replay",
                          headers={"Content-Type": "application/json"}).json()
    assert replay["match"] is True
    assert replay["replay"]["decision"] == decision["decision"]


def test_harvest_flow_dry_run_uses_the_context(client):
    made = _project(client)
    r = client.post(f"/api/v1/projects/{made['id']}/flows/{made['flow_id']}/dry-run",
                    json={"ctx": {"next_ep": 3, "max_episodes": 20}})
    assert r.status_code == 200, r.text
    assert r.json()["decision"]["decision"] == "continue"
    r = client.post(f"/api/v1/projects/{made['id']}/flows/{made['flow_id']}/dry-run",
                    json={"ctx": {"next_ep": 20, "max_episodes": 20}})
    assert r.json()["decision"]["decision"] == "next_target"


def test_a_rerun_episode_is_kept_over_http(client):
    made = _project(client)
    pid = made["id"]
    run = client.post(f"/api/v1/projects/{pid}/runs", json={"key": "1hyq"})
    assert run.status_code == 201
    for value in (0.864, None):
        r = client.post(f"/api/v1/runs/{run.json()['id']}/metrics", json={
            "points": [{"key": "b_q_mean", "step": 12, "value": value}]})
        assert r.status_code == 204, r.text
    series = client.get(f"/api/v1/runs/{run.json()['id']}/metrics"
                        "?keys=b_q_mean").json()["series"]["b_q_mean"]
    assert series == [[12, 0.864], [12, None]]


def test_a_retried_batch_is_stored_once(client):
    pid = _project(client)["id"]
    body = {"run": "1hyq", "points": [
        {"id": "batch-0", "key": "loss", "step": 1, "value": 0.5},
        {"id": "batch-1", "key": "acc", "step": 1, "value": 0.9}]}
    for _ in range(2):
        r = client.post(f"/api/v1/projects/{pid}/ingest/metrics", json=body)
        assert r.status_code == 204, r.text
    run = [r for r in client.get(f"/api/v1/projects/{pid}/runs").json()["runs"]
           if r["key"] == "1hyq"][0]
    series = client.get(f"/api/v1/runs/{run['id']}/metrics"
                        "?keys=loss,acc").json()["series"]
    assert series["loss"] == [[1.0, 0.5]]
    assert series["acc"] == [[1.0, 0.9]]


def test_a_run_registration_carries_tags_and_keeps_unset_fields(client):
    pid = _project(client)["id"]
    url = f"/api/v1/projects/{pid}/runs"
    made = client.post(url, json={"key": "1hyq", "tags": ["baseline", "v2"],
                                  "config": {"lr": 3e-4}})
    assert made.status_code == 201, made.text
    # A later registration that only names the run must not wipe either.
    client.post(url, json={"key": "1hyq", "name": "1HYQ"})
    run = [r for r in client.get(url).json()["runs"] if r["key"] == "1hyq"][0]
    assert run["tags"] == ["baseline", "v2"]
    assert run["config"] == {"lr": 3e-4}
    assert run["name"] == "1HYQ"
    # An explicit empty list is how a caller clears tags.
    client.post(url, json={"key": "1hyq", "tags": []})
    run = [r for r in client.get(url).json()["runs"] if r["key"] == "1hyq"][0]
    assert run["tags"] == []


def test_an_ingest_token_can_write_but_not_read(client):
    made = _project(client)
    pid = made["id"]
    token = client.post("/api/v1/auth/tokens", json={
        "name": "kernel", "scopes": ["ingest"], "project_id": pid,
    }).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    r = client.post(f"/api/v1/projects/{pid}/ingest/metrics", headers=headers,
                    json={"run": "1nar", "points": [
                        {"key": "b_q_mean", "step": 1, "value": 0.5}]})
    assert r.status_code == 204, r.text
    assert client.get(f"/api/v1/projects/{pid}", headers=headers).status_code == 404
    runs = client.get(f"/api/v1/projects/{pid}/runs").json()["runs"]
    assert [r["key"] for r in runs] == ["1nar"]


def test_a_kernel_heartbeat_updates_the_live_run(client):
    pid = _project(client)["id"]
    token = client.post("/api/v1/auth/tokens", json={
        "name": "kernel", "scopes": ["ingest"], "project_id": pid,
    }).json()["token"]
    r = client.post(f"/api/v1/projects/{pid}/ingest/session",
                    headers={"X-Auth-Token": token},
                    json={"tag": "3bh0", "ep": 3, "max_episodes": 20,
                          "q_mean": 0.81, "q_site_mean": 0.79,
                          "fit_best": 2150.0, "fit_mean": 2100.0,
                          "n_survivors": 7, "steps_mean": 2500.0,
                          "env": [5.6, 291.0, 0.2], "site_gate": True,
                          "ts": 123.0})
    assert r.status_code == 204, r.text
    run = client.get(f"/api/v1/projects/{pid}/runs").json()["runs"][0]
    assert run["key"] == "3bh0"
    assert run["state"] == "running"
    assert run["summary"]["episodes"] == 4
    assert run["summary"]["last_q"] == 0.81
    assert run["summary"]["best_q"] == 0.81
    assert run["summary"]["last_env"] == {"ph": 5.6, "temp": 291.0,
                                         "ionic": 0.2}
    series = client.get(
        f"/api/v1/runs/{run['id']}/metrics?keys=b_q_mean,fit_best"
    ).json()["series"]
    assert series["b_q_mean"] == [[3.0, 0.81]]
    assert series["fit_best"] == [[3.0, 2150.0]]


def test_a_session_heartbeat_needs_the_projects_token(client):
    pid = _project(client)["id"]
    assert client.post(f"/api/v1/projects/{pid}/ingest/session",
                       json={"tag": "3bh0", "ep": 0}).status_code == 401
    other = client.post("/api/v1/orgs", json={"slug": "o2", "name": "O2"}).json()
    stranger = client.post("/api/v1/projects", json={
        "org_id": other["id"], "slug": "other", "name": "Other"}).json()
    token = client.post("/api/v1/auth/tokens", json={
        "name": "kernel", "scopes": ["ingest"], "project_id": stranger["id"],
    }).json()["token"]
    r = client.post(f"/api/v1/projects/{pid}/ingest/session",
                    headers={"X-Auth-Token": token},
                    json={"tag": "3bh0", "ep": 0})
    assert r.status_code == 404


def test_a_bad_token_is_401(client):
    r = client.get("/api/v1/projects", headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


def test_another_orgs_project_is_404_not_403(client):
    made = _project(client)
    stranger = TestClient(client.app)
    _login(stranger, "c@d")
    assert stranger.get(f"/api/v1/projects/{made['id']}").status_code == 404
    assert stranger.get("/api/v1/projects").json()["projects"] == []


def test_pathb_rows_are_deduped_like_the_summary(client):
    pid = _project(client)["id"]
    run = client.post(f"/api/v1/projects/{pid}/runs", json={"key": "1hyq"}).json()
    add(client.app.state.db_path, RunTable, run_id=run["id"], kind="pathb",
        header=json.dumps(["ep", "mutations", "fitness"]),
        rows=json.dumps([["0", "A5V", "2200"], ["0", "A5V", "2280"],
                         ["0", "L9F", "2100"]]),
        nrows=3, sha256="x", updated_at=0)
    rows = client.get(f"/api/v1/runs/{run['id']}/tables/pathb").json()["rows"]
    assert rows == [["0", "A5V", "2280"], ["0", "L9F", "2100"]]


def test_layouts_round_trip(client):
    pid = _project(client)["id"]
    doc = {"title": "wall", "panels": [{"type": "line", "keys": ["b_q_mean"]}]}
    assert client.get(f"/api/v1/projects/{pid}/layouts/default").status_code == 200
    assert client.put(f"/api/v1/projects/{pid}/layouts/default",
                      json={"doc": doc}).status_code == 200
    assert client.get(f"/api/v1/projects/{pid}/layouts/default").json()["doc"] == doc


def test_a_form_post_cannot_mutate(client):
    r = client.post("/api/v1/orgs", data={"slug": "x", "name": "x"})
    assert r.status_code == 415


def _ingest_token(client, pid: str) -> dict:
    token = client.post("/api/v1/auth/tokens", json={
        "name": "kernel", "scopes": ["ingest"], "project_id": pid,
    }).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_a_kernel_uploads_figures_that_the_dashboard_serves(client):
    pid = _project(client)["id"]
    headers = _ingest_token(client, pid)
    # The client registers its run with its config before the first point.
    r = client.post(f"/api/v1/projects/{pid}/runs", headers=headers,
                    json={"key": "1hyq", "config": {"lr": 3e-4}})
    assert r.status_code == 201, r.text
    figure = b"\x89PNG\r\n\x1a\n" + b"0" * 64

    shas = []
    for step in (1, 2):
        r = client.post(
            f"/api/v1/projects/{pid}/ingest/media?run=1hyq&key=figure&step={step}",
            headers={**headers, "Content-Type": "image/png"}, content=figure)
        assert r.status_code == 201, r.text
        shas.append(r.json()["sha256"])
    assert shas[0] == shas[1]

    run = client.get(f"/api/v1/projects/{pid}/runs").json()["runs"][0]
    listed = client.get(f"/api/v1/runs/{run['id']}/media?key=figure").json()
    assert [m["step"] for m in listed["media"]] == [2, 1]
    assert listed["keys"] == ["figure"]

    got = client.get(f"/api/v1/media/{listed['media'][0]['id']}")
    assert got.status_code == 200
    assert got.headers["content-type"] == "image/png"
    assert got.content == figure

    # Two steps, one file on disk.
    blob_root = os.path.join(os.path.dirname(client.app.state.db_path), "blobs")
    stored = [p for _, _, files in os.walk(blob_root) for p in files]
    assert len(stored) == 1


def test_media_needs_project_access(client):
    pid = _project(client)["id"]
    headers = _ingest_token(client, pid)
    r = client.post(f"/api/v1/projects/{pid}/ingest/media?run=1hyq",
                    headers={**headers, "Content-Type": "image/png"},
                    content=b"x")
    assert r.status_code == 201

    other_org = client.post("/api/v1/orgs", json={"slug": "two", "name": "Two"}).json()
    other = client.post("/api/v1/projects", json={
        "org_id": other_org["id"], "slug": "elsewhere", "name": "Elsewhere"}).json()
    assert client.post(f"/api/v1/projects/{other['id']}/ingest/media?run=1hyq",
                       headers={**headers, "Content-Type": "image/png"},
                       content=b"x").status_code == 404

    # An ingest token cannot read the figure back either.
    made = client.get(f"/api/v1/projects/{pid}/runs").json()["runs"][0]
    listed = client.get(f"/api/v1/runs/{made['id']}/media").json()["media"]
    assert listed
    assert client.get(f"/api/v1/media/{listed[0]['id']}",
                      headers=headers).status_code == 404

# --------------------------------------------------------------- invitations
def test_only_admins_manage_invites(client):
    _login(client)
    assert client.get("/api/v1/admin/invites").status_code == 403
    assert client.post("/api/v1/admin/invites", json={}).status_code == 403
    assert client.get("/api/v1/admin/users").status_code == 403


def test_registration_needs_a_valid_invite(client):
    r = client.post("/api/v1/auth/register", json={
        "code": "spice_inv_nope", "email": "new@x", "password": "longenough"})
    assert r.status_code == 400


def test_admin_invite_registers_exactly_one_account(client):
    _login(client, "root@x")
    made = client.post("/api/v1/admin/invites",
                       json={"email": "new@x", "ttl_days": 7})
    assert made.status_code == 201, made.text
    code = made.json()["code"]
    assert code.startswith("spice_inv_")

    # The code is bound to the invited address.
    r = client.post("/api/v1/auth/register", json={
        "code": code, "email": "other@x", "password": "longenough"})
    assert r.status_code == 400

    client.cookies.clear()
    r = client.post("/api/v1/auth/register", json={
        "code": code, "email": "new@x", "name": "New", "password": "longenough"})
    assert r.status_code == 201, r.text
    assert r.json()["user"]["email"] == "new@x"
    # Registration signs the new account in.
    assert client.get("/api/v1/auth/me").json()["user"]["email"] == "new@x"

    client.cookies.clear()
    again = client.post("/api/v1/auth/register", json={
        "code": code, "email": "third@x", "password": "longenough"})
    assert again.status_code == 400


def test_admin_can_revoke_an_invite(client):
    _login(client, "root@x")
    made = client.post("/api/v1/admin/invites", json={"ttl_days": 0}).json()
    assert client.delete(
        f"/api/v1/admin/invites/{made['id']}",
        headers={"Content-Type": "application/json"}).status_code == 200
    client.cookies.clear()
    r = client.post("/api/v1/auth/register", json={
        "code": made["code"], "email": "z@x", "password": "longenough"})
    assert r.status_code == 400


# ------------------------------------------------------------- own profile
def test_a_member_edits_their_own_profile(client):
    _login(client)
    r = client.patch("/api/v1/auth/me", json={"name": "Ada"})
    assert r.status_code == 200 and r.json()["user"]["name"] == "Ada"

    # Email and password changes need the current password.
    assert client.patch("/api/v1/auth/me",
                        json={"email": "ada@x"}).status_code == 403
    r = client.patch("/api/v1/auth/me", json={
        "email": "ada@x", "current_password": PASSWORD})
    assert r.status_code == 200, r.text
    assert client.get("/api/v1/auth/me").json()["user"]["email"] == "ada@x"

    r = client.patch("/api/v1/auth/me", json={
        "current_password": PASSWORD, "new_password": "new password!"})
    assert r.status_code == 200, r.text
    # The session that made the change survives; the old password does not.
    assert client.get("/api/v1/auth/me").json()["user"]["email"] == "ada@x"
    client.cookies.clear()
    assert client.post("/api/v1/auth/login", json={
        "email": "ada@x", "password": PASSWORD}).status_code == 401
    assert client.post("/api/v1/auth/login", json={
        "email": "ada@x", "password": "new password!"}).status_code == 200


def test_profile_email_must_be_free(client):
    _login(client)
    r = client.patch("/api/v1/auth/me", json={
        "email": "c@d", "current_password": PASSWORD})
    assert r.status_code == 409


def test_an_org_admin_renames_the_lab(client):
    _project(client)                       # a@b owns the new org
    org = client.get("/api/v1/orgs").json()["orgs"][0]
    r = client.patch(f"/api/v1/orgs/{org['id']}", json={"name": "Renamed Lab"})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Renamed Lab"
    assert client.get("/api/v1/orgs").json()["orgs"][0]["name"] == "Renamed Lab"

    client.cookies.clear()
    _login(client, "c@d")                   # not a member of that org
    assert client.patch(f"/api/v1/orgs/{org['id']}",
                        json={"name": "Nope"}).status_code == 404


def test_adapter_catalog_and_dashboard_presets(client):
    _login(client)
    adapters = {a["name"]: a for a in
                client.get("/api/v1/exec/adapters").json()["adapters"]}
    assert {"none", "kaggle", "local", "slurm"} <= set(adapters)
    assert any(f["name"] == "partition" for f in adapters["slurm"]["fields"])
    presets = client.get("/api/v1/panels/presets").json()["presets"]
    assert {"generic", "spice-posttrain"} <= {p["kind"] for p in presets}


def test_a_project_keeps_a_slurm_exec_block(client):
    made = _project(client)
    config = {"source": {"type": "ingest"}, "adapter": "slurm",
              "exec": {"command": "python train.py", "partition": "gpu",
                       "time_limit": "04:00:00"}}
    r = client.patch(f"/api/v1/projects/{made['id']}", json={"config": config})
    assert r.status_code == 200, r.text
    kept = r.json()["project"]["config"]
    assert kept["adapter"] == "slurm"
    assert kept["exec"]["partition"] == "gpu"


PLUGIN = '''
META = {"name": "pbs", "label": "PBS", "description": "A local test adapter",
        "fields": [{"name": "queue", "label": "Queue"}]}

class Adapter:
    def __init__(self, config):
        self.config = config

    def push(self, spec):
        return "1"

    def status(self, external_id):
        return "running"

    def output(self, external_id, pattern, dest):
        return []

    def logs(self, external_id):
        return ""

    def cancel(self, external_id):
        pass
'''


def test_an_admin_installs_and_removes_an_adapter(client):
    _login(client, "root@x")
    r = client.post("/api/v1/admin/adapters",
                    json={"filename": "pbs.py", "source": PLUGIN})
    assert r.status_code == 201, r.text
    assert r.json()["adapter"]["name"] == "pbs"

    listed = client.get("/api/v1/exec/adapters").json()["adapters"]
    assert "pbs" in {a["name"] for a in listed}
    from spice_monitor.adapters import registry
    adapter = registry.build("pbs", {"queue": "gpu"})
    assert adapter.config == {"queue": "gpu"}

    assert client.delete("/api/v1/admin/adapters/pbs",
                        headers={"Content-Type": "application/json"}).status_code == 200
    listed = client.get("/api/v1/exec/adapters").json()["adapters"]
    assert "pbs" not in {a["name"] for a in listed}


def test_installing_an_adapter_is_admin_only(client):
    _login(client)
    assert client.get("/api/v1/admin/adapters").status_code == 403
    r = client.post("/api/v1/admin/adapters",
                    json={"filename": "pbs.py", "source": PLUGIN})
    assert r.status_code == 403


def test_a_broken_or_reserved_plugin_is_refused(client):
    _login(client, "root@x")
    r = client.post("/api/v1/admin/adapters",
                    json={"filename": "bad.py", "source": "raise RuntimeError('boom')"})
    assert r.status_code == 400 and "boom" in r.text
    assert "bad" not in {a["name"] for a in
                         client.get("/api/v1/admin/adapters").json()["adapters"]}

    reserved = PLUGIN.replace('"pbs"', '"slurm"')
    r = client.post("/api/v1/admin/adapters",
                    json={"filename": "mine.py", "source": reserved})
    assert r.status_code == 400 and "built-in" in r.text


def test_board_cards_move_between_columns(client):
    made = _project(client)
    pid = made["id"]
    first = client.post(f"/api/v1/projects/{pid}/tasks",
                        json={"title": "Run the eval"}).json()["task"]
    assert first["status"] == "backlog"
    second = client.post(f"/api/v1/projects/{pid}/tasks",
                         json={"title": "Write up", "status": "doing",
                               "priority": 1}).json()["task"]

    moved = client.patch(f"/api/v1/projects/{pid}/tasks/{first['id']}",
                         json={"status": "doing"}).json()["task"]
    assert moved["status"] == "doing"
    assert moved["position"] > second["position"]

    assert client.patch(f"/api/v1/projects/{pid}/tasks/{first['id']}",
                        json={"status": "shipped"}).status_code == 400
    assert client.patch("/api/v1/projects/nope/tasks/" + first["id"],
                        json={"status": "done"}).status_code == 404
    assert client.delete(f"/api/v1/projects/{pid}/tasks/{first['id']}",
                         headers={"Content-Type": "application/json"}
                         ).status_code == 200
    left = client.get(f"/api/v1/projects/{pid}/tasks").json()["tasks"]
    assert [t["title"] for t in left] == ["Write up"]


def test_admin_exports_and_rotates_the_monitor_key(client):
    import shutil
    if not shutil.which("ssh-keygen"):
        pytest.skip("ssh-keygen is not installed")
    _login(client, "root@x")
    first = client.get("/api/v1/admin/ssh").json()
    assert first["public_key"].startswith("ssh-ed25519 ")
    rotated = client.post("/api/v1/admin/ssh/rotate",
                          headers={"Content-Type": "application/json"}).json()
    assert rotated["public_key"].startswith("ssh-ed25519 ")
    assert rotated["public_key"] != first["public_key"]

    bad = client.post("/api/v1/admin/ssh/test", json={"host": "not a host"})
    assert bad.status_code == 200 and bad.json()["ok"] is False


# --------------------------------------------------------------- run graphs
def test_graph_create_validate_run_and_list(client):
    pid = _project(client)["id"]
    catalog = client.get("/api/v1/graphs/nodes").json()["nodes"]
    assert [node["type"] for node in catalog] == [
        "run", "session", "eval", "state", "condition", "merge", "note",
        "container"]

    bad = client.post(f"/api/v1/projects/{pid}/graphs", json={
        "name": "broken",
        "doc": {"nodes": [{"id": "a", "type": "script", "data": {}}],
                "edges": []}})
    assert bad.status_code == 400

    doc = {"nodes": [{"id": "make", "type": "run",
                      "data": {"run_key": "1hyq"}}], "edges": []}
    created = client.post(f"/api/v1/projects/{pid}/graphs",
                          json={"name": "One run", "doc": doc})
    assert created.status_code == 201, created.text
    graph_id = created.json()["id"]

    listed = client.get(f"/api/v1/projects/{pid}/graphs").json()["graphs"]
    assert [item["id"] for item in listed] == [graph_id]

    started = client.post(f"/api/v1/projects/{pid}/graphs/{graph_id}/run",
                          json={"ctx": {"note": "test"}})
    assert started.status_code == 201, started.text
    run_id = started.json()["id"]

    deadline = time.time() + 10
    run = None
    while time.time() < deadline:
        run = client.get(f"/api/v1/graph-runs/{run_id}").json()["run"]
        if run["status"] != "running":
            break
        time.sleep(0.05)
    assert run["status"] == "succeeded", run
    assert run["nodes"][0]["state"] == "succeeded"
    assert run["nodes"][0]["run_id"]

    runs = client.get(f"/api/v1/projects/{pid}/graph-runs").json()["runs"]
    assert [item["id"] for item in runs] == [run_id]


def test_a_graph_is_scoped_to_its_project(client):
    pid = _project(client)["id"]
    doc = {"nodes": [{"id": "make", "type": "run",
                      "data": {"run_key": "1hyq"}}], "edges": []}
    graph_id = client.post(f"/api/v1/projects/{pid}/graphs",
                           json={"name": "g", "doc": doc}).json()["id"]

    other_org = client.post("/api/v1/orgs",
                            json={"slug": "two", "name": "Two"}).json()
    other = client.post("/api/v1/projects", json={
        "org_id": other_org["id"], "slug": "elsewhere", "name": "Elsewhere"}
    ).json()
    assert client.get(
        f"/api/v1/projects/{other['id']}/graphs/{graph_id}").status_code == 404


def test_compare_series_returns_several_runs_and_respects_the_project(client):
    pid = _project(client)["id"]
    headers = _ingest_token(client, pid)
    for key, value in (("a", 0.1), ("b", 0.2)):
        made = client.post(f"/api/v1/projects/{pid}/ingest/metrics",
                           headers=headers, json={"run": key, "points": [
                               {"key": "loss", "step": 1, "value": value}]})
        assert made.status_code == 204, made.text
    ids = [run["id"] for run in
           client.get(f"/api/v1/projects/{pid}/runs").json()["runs"]]

    out = client.get(f"/api/v1/projects/{pid}/series",
                     params={"runs": ",".join(ids), "keys": "loss"}).json()
    assert sorted(run["key"] for run in out["runs"]) == ["a", "b"]
    assert out["runs"][0]["series"]["loss"][0][1] == pytest.approx(0.2)

    other_org = client.post("/api/v1/orgs",
                            json={"slug": "two", "name": "Two"}).json()
    other = client.post("/api/v1/projects", json={
        "org_id": other_org["id"], "slug": "elsewhere", "name": "Elsewhere"}
    ).json()
    leaked = client.get(f"/api/v1/projects/{other['id']}/series",
                        params={"runs": ids[0]}).json()
    assert leaked["runs"] == []


def test_cancel_stops_the_job_when_the_platform_cannot_cancel(tmp_path,
                                                              monkeypatch):
    """Kaggle has no cancel endpoint; the job row must still end.

    The executor polls the row rather than the platform, so a refused adapter
    cancel cannot leave a job running and retrying sessions.
    """
    db_path = str(tmp_path / "m.db")
    init_sync(db_path)
    _seed(db_path, "root@x", "root", admin=1)
    app = create_app(db_path, frontend_dir=str(tmp_path / "nofront"),
                     watch=False)
    with TestClient(app) as c:
        _login(c, "root@x")
        org = c.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"}).json()
        made = c.post("/api/v1/projects", json={
            "org_id": org["id"], "slug": "posttrain", "name": "Posttrain",
            "config": {"adapter": "kaggle", "exec": {}}})
        assert made.status_code == 201, made.text
        pid = made.json()["id"]
        now = time.time()
        add(db_path, ExecJob, id="j1", project_id=pid, spec="{}",
            state="running", created_at=now, updated_at=now)

        class NoCancel:
            def cancel(self, external_id=""):
                raise AdapterError("the platform has no cancel endpoint")

        monkeypatch.setattr(registry, "build", lambda *a, **k: NoCancel())
        out = c.post("/api/v1/exec/jobs/j1/actions", json={"action": "cancel"})
        assert out.status_code == 200, out.text
        assert "no cancel endpoint" in out.json()["note"]

        job = c.get("/api/v1/exec/jobs/j1").json()["job"]
        assert job["state"] == "canceled"
        assert "no cancel endpoint" in job["error"]
