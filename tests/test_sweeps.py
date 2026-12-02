# SPDX-License-Identifier: AGPL-3.0-or-later

import time

import pytest
from fastapi.testclient import TestClient

from spice_monitor.auth.passwords import hash_password
from spice_monitor.server.app import create_app
from spice_monitor.store import sweeps
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import User

from sync_store import add

PASSWORD = "correct horse battery"


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "s.db")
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


def _make(c, pid, **over):
    body = {"name": "lr", "method": "grid",
            "params": {"lr": [0.1, 0.01], "batch": [32, 64]}}
    body.update(over)
    return c.post(f"/api/v1/projects/{pid}/sweeps", json=body)


def test_grid_trials_follow_the_declared_order():
    clean, combos = sweeps.expand({"params": {"b": [1, 2], "a": ["x", "y"]}})
    assert list(clean["params"]) == ["a", "b"]
    assert combos == [
        {"a": "x", "b": 1}, {"a": "y", "b": 1},
        {"a": "x", "b": 2}, {"a": "y", "b": 2}]
    assert clean["count"] == 4


def test_random_is_seeded_and_unique():
    spec = {"method": "random", "params": {"x": list(range(20)), "y": [0, 1]},
            "budget": 12, "seed": 7}
    _, first = sweeps.expand(spec)
    _, second = sweeps.expand(spec)
    assert first == second
    assert len({tuple(sorted(row.items())) for row in first}) == 12


def test_a_space_larger_than_the_cap_needs_a_budget():
    big = {"x": list(range(25)), "y": list(range(25))}
    with pytest.raises(ValueError, match="budget"):
        sweeps.expand({"params": big})
    _, combos = sweeps.expand({"params": big, "budget": 5})
    assert len(combos) == 5


def test_bad_specs_are_rejected():
    for spec in ({}, {"params": {}}, {"params": {"x": []}},
                 {"params": {"x": [{"nested": 1}]}},
                 {"params": {"x": [1]}, "budget": 0},
                 {"params": {"x": [1]}, "method": "bayes"}):
        with pytest.raises(ValueError):
            sweeps.expand(spec)


def test_create_list_and_claim_each_trial_once(client):
    c, project = client
    pid = project["id"]
    made = _make(c, pid)
    assert made.status_code == 201, made.text
    sweep = made.json()
    assert sweep["counts"]["total"] == 4
    assert sweep["counts"]["pending"] == 4
    assert len(sweep["trials"]) == 4

    first = c.post(f"/api/v1/sweeps/{sweep['id']}/claim", json={"worker": "w1"}).json()
    second = c.post(f"/api/v1/sweeps/{sweep['id']}/claim", json={"worker": "w1"}).json()
    assert first["trial"]["index_no"] == 0
    assert second["trial"]["index_no"] == 1
    assert first["trial"]["id"] != second["trial"]["id"]
    assert first["trial"]["claimed_by"] == "w1"

    run = c.post(f"/api/v1/projects/{pid}/runs", json={"key": "try-0"}).json()
    done = c.post(f"/api/v1/sweeps/{sweep['id']}/trials/{first['trial']['id']}",
                  json={"state": "complete", "run": "try-0", "note": "best"})
    assert done.status_code == 200, done.text
    assert done.json()["trial"]["run_id"] == run["id"]
    assert done.json()["trial"]["note"] == "best"

    again = c.post(f"/api/v1/sweeps/{sweep['id']}/trials/{first['trial']['id']}",
                   json={"state": "failed"})
    assert again.status_code == 409

    listed = c.get(f"/api/v1/projects/{pid}/sweeps").json()["sweeps"]
    assert listed[0]["counts"]["claimed"] == 1
    assert listed[0]["counts"]["complete"] == 1


def test_the_last_terminal_trial_closes_the_sweep(client):
    c, project = client
    sweep = _make(c, project["id"], params={"x": [1]}).json()
    c.post(f"/api/v1/sweeps/{sweep['id']}/claim", json={})
    trial_id = sweep["trials"][0]["id"]
    c.post(f"/api/v1/sweeps/{sweep['id']}/trials/{trial_id}",
           json={"state": "failed"})
    after = c.get(f"/api/v1/sweeps/{sweep['id']}").json()
    assert after["state"] == "closed"
    assert c.post(f"/api/v1/sweeps/{sweep['id']}/claim", json={}).json()["trial"] is None


def test_an_external_suggester_builds_the_trials(tmp_path):
    import sys

    script = tmp_path / "suggest.py"
    script.write_text(
        "import json, sys\n"
        "d = json.load(sys.stdin)\n"
        "print(json.dumps([{'lr': round(0.1 * (i + 1), 3)} for i in range(d['count'])]))\n")
    spec = {"method": "optuna", "params": {"lr": [0.001]}, "budget": 3,
            "command": f"{sys.executable} {script}"}
    clean, combos = sweeps.expand(spec)
    assert clean["method"] == "optuna"
    assert combos == [{"lr": 0.1}, {"lr": 0.2}, {"lr": 0.3}]
    with pytest.raises(ValueError, match="command"):
        sweeps.expand({"method": "ray", "params": {"lr": [0.1]}})


def test_launch_creates_a_job_from_the_trial(client, monkeypatch):
    from spice_monitor.server import api

    c, project = client
    sweep = _make(c, project["id"], params={"lr": [0.1]}).json()
    started = []

    async def fake_start(app, conn, project, job_id):
        started.append(job_id)

    monkeypatch.setattr(api.sweeps, "_start_runner", fake_start)
    made = c.post(f"/api/v1/sweeps/{sweep['id']}/trials/{sweep['trials'][0]['id']}/launch",
                  json={"spec": {"queue": ["exp"], "max_episodes": 2}})
    assert made.status_code == 201, made.text
    job_id = made.json()["job"]
    assert started == [job_id]
    trial = made.json()["trial"]
    assert trial["state"] == "claimed" and trial["job_id"] == job_id
    job = c.get(f"/api/v1/exec/jobs/{job_id}").json()["job"]
    assert job["spec"]["params"] == {"lr": 0.1}
    assert job["spec"]["sweep"]["trial_id"] == trial["id"]


def test_duplicate_names_and_foreign_sweeps_are_refused(client):
    c, project = client
    pid = project["id"]
    made = _make(c, pid).json()
    assert _make(c, pid).status_code == 400
    org = c.get("/api/v1/orgs").json()["orgs"][0]
    other = c.post("/api/v1/projects", json={
        "org_id": org["id"], "slug": "q", "name": "Q", "config": {}}).json()
    token = c.post("/api/v1/auth/tokens", json={
        "name": "kernel", "scopes": ["ingest"], "project_id": other["id"]}).json()
    bare = TestClient(c.app)
    headers = {"Authorization": f"Bearer {token['token']}"}
    assert bare.get(f"/api/v1/sweeps/{made['id']}",
                    headers=headers).status_code == 404
    assert bare.post(f"/api/v1/sweeps/{made['id']}/claim", json={},
                     headers=headers).status_code == 404

def test_bayes_starts_small_and_grows_one_trial_at_a_time():
    clean, combos = sweeps.expand({
        "method": "bayes", "params": {"x": list(range(100))},
        "budget": 20, "objective": {"metric": "score", "goal": "max"}})
    assert clean["objective"] == {"metric": "score", "goal": "max"}
    assert len(combos) == 5
    with pytest.raises(ValueError):
        sweeps.expand({"method": "bayes", "params": {"x": [1, 2]}})


def test_bayes_prefers_a_region_around_the_best_points():
    from spice_monitor.exec import bayes

    params = {"x": [round(index / 20, 2) for index in range(21)]}
    history = [{"params": {"x": value}, "value": -((value - 0.7) ** 2) * 100}
               for value in (0.0, 0.15, 0.35, 0.5, 0.85, 1.0)]
    picks = bayes.pick(params, history, 1, 3, "max",
                       avoid=[{"x": value} for value, _ in
                              ((point, 0) for point in
                               (0.0, 0.15, 0.35, 0.5, 0.85, 1.0))])
    assert abs(picks[0]["x"] - 0.7) <= 0.2
    low = bayes.pick(params, history, 1, 3, "min",
                     avoid=[{"x": 0.0}, {"x": 0.15}, {"x": 0.35},
                            {"x": 0.5}, {"x": 0.85}, {"x": 1.0}])
    assert low[0]["x"] in (0.0, 0.05, 0.1, 0.15, 0.85, 0.9, 0.95, 1.0)


def test_next_endpoint_grows_a_bayes_sweep(client):
    c, project = client
    pid = project["id"]
    created = _make(c, pid, name="tune", method="bayes", budget=8,
                    params={"x": list(range(10))},
                    objective={"metric": "score", "goal": "max"})
    assert created.status_code == 201, created.text
    sweep = created.json()
    assert len(sweep["trials"]) == 5
    for index, _ in enumerate(range(5)):
        claimed = c.post(f"/api/v1/sweeps/{sweep['id']}/claim", json={}).json()["trial"]
        run_key = f"run{index}"
        score = -((claimed["params"]["x"] - 7) ** 2)
        made = c.post(f"/api/v1/projects/{pid}/ingest/heartbeat",
                      json={"run": run_key, "data": {"score": score}})
        assert made.status_code == 204, made.text
        done = c.post(f"/api/v1/sweeps/{sweep['id']}/trials/{claimed['id']}",
                      json={"state": "complete", "run": run_key})
        assert done.status_code == 200, done.text
    for _ in range(3):
        grown = c.post(f"/api/v1/sweeps/{sweep['id']}/next", json={})
        assert grown.status_code == 201, grown.text
    full = c.post(f"/api/v1/sweeps/{sweep['id']}/next", json={})
    assert full.status_code == 409
    fresh = c.post(f"/api/v1/projects/{pid}/sweeps", json={
        "name": "plain", "method": "grid", "params": {"x": [1, 2]}}).json()
    wrong = c.post(f"/api/v1/sweeps/{fresh['id']}/next", json={})
    assert wrong.status_code == 400


def _finish(c, pid, sweep_id, score, index):
    claimed = c.post(f"/api/v1/sweeps/{sweep_id}/claim", json={}).json()["trial"]
    run_key = f"s{index}"
    assert c.post(f"/api/v1/projects/{pid}/ingest/heartbeat",
                  json={"run": run_key, "data": {"score": score}}).status_code == 204
    done = c.post(f"/api/v1/sweeps/{sweep_id}/trials/{claimed['id']}",
                  json={"state": "complete", "run": run_key})
    assert done.status_code == 200, done.text
    return claimed


def test_early_stop_cancels_pending_trials_after_patience(client):
    c, project = client
    pid = project["id"]
    made = _make(c, pid, name="stall", budget=5,
                 params={"x": [1, 2, 3, 4, 5]},
                 objective={"metric": "score", "goal": "min"},
                 early_stop={"patience": 2})
    assert made.status_code == 201, made.text
    sweep = made.json()
    assert sweep["spec"]["early_stop"] == {"patience": 2, "min_delta": 0.0}
    for index, score in enumerate((0.5, 0.6, 0.7)):
        _finish(c, pid, sweep["id"], score, index)
    after = c.get(f"/api/v1/sweeps/{sweep['id']}").json()
    assert after["state"] == "stopped"
    assert after["counts"]["canceled"] == 2
    assert after["counts"]["pending"] == 0


def test_early_stop_target_stops_on_the_first_hit(client):
    c, project = client
    pid = project["id"]
    made = _make(c, pid, name="hit", budget=3, params={"x": [1, 2, 3]},
                 objective={"metric": "score", "goal": "min"},
                 early_stop={"patience": 5, "target": 0.2})
    sweep = made.json()
    _finish(c, pid, sweep["id"], 0.1, 0)
    after = c.get(f"/api/v1/sweeps/{sweep['id']}").json()
    assert after["state"] == "stopped"
    assert after["counts"]["canceled"] == 2


def test_early_stop_needs_an_objective_and_a_sane_patience(client):
    c, project = client
    pid = project["id"]
    blind = _make(c, pid, name="blind", method="random", budget=4,
                  params={"x": list(range(10))},
                  early_stop={"patience": 2})
    assert blind.status_code == 400
    assert "objective" in blind.json()["detail"]
    silly = _make(c, pid, name="silly", method="random", budget=3,
                  params={"x": [1, 2, 3]},
                  objective={"metric": "score", "goal": "max"},
                  early_stop={"patience": 0})
    assert silly.status_code == 400


def test_a_stopped_bayes_sweep_resumes_after_a_reopen(client):
    c, project = client
    pid = project["id"]
    made = _make(c, pid, name="early", method="bayes", budget=6,
                 params={"x": list(range(20))},
                 objective={"metric": "score", "goal": "max"},
                 early_stop={"patience": 5, "target": 10})
    sweep = made.json()
    _finish(c, pid, sweep["id"], 50.0, 0)
    stopped = c.get(f"/api/v1/sweeps/{sweep['id']}").json()
    assert stopped["state"] == "stopped"
    assert c.post(f"/api/v1/sweeps/{sweep['id']}/next", json={}).status_code == 409
    reopened = next(row for row in stopped["trials"] if row["state"] == "canceled")
    assert c.post(f"/api/v1/sweeps/{sweep['id']}/trials/{reopened['id']}",
                  json={"state": "pending"}).status_code == 200
    assert c.get(f"/api/v1/sweeps/{sweep['id']}").json()["state"] == "open"
    assert c.post(f"/api/v1/sweeps/{sweep['id']}/next", json={}).status_code == 201


def test_pruning_cancels_a_running_trial_that_trails_the_median(client):
    c, project = client
    pid = project["id"]
    made = _make(c, pid, name="live", budget=4,
                 params={"x": [1, 2, 3, 4]},
                 objective={"metric": "score", "goal": "min"},
                 pruning={"min_trials": 2})
    assert made.status_code == 201, made.text
    sweep = made.json()
    assert sweep["spec"]["pruning"] == {"min_trials": 2, "min_delta": 0.0}
    for index, score in enumerate((0.5, 0.6)):
        _finish(c, pid, sweep["id"], score, index)
    claimed = c.post(f"/api/v1/sweeps/{sweep['id']}/claim", json={}).json()["trial"]
    live = c.post(f"/api/v1/projects/{pid}/ingest/heartbeat",
                  json={"run": "live", "data": {"score": 0.9}})
    assert live.status_code == 204
    bound = c.post(f"/api/v1/sweeps/{sweep['id']}/trials/{claimed['id']}",
                   json={"state": "running", "run": "live"})
    assert bound.status_code == 200, bound.text
    beat = c.post(f"/api/v1/projects/{pid}/ingest/heartbeat",
                  json={"run": "live", "data": {"score": 0.9}})
    assert beat.status_code == 204
    after = c.get(f"/api/v1/sweeps/{sweep['id']}").json()
    pruned = next(row for row in after["trials"] if row["id"] == claimed["id"])
    assert pruned["state"] == "canceled"
    assert "pruned" in pruned["note"]
    assert after["state"] == "open"
    _finish(c, pid, sweep["id"], 0.4, 2)
    assert c.get(f"/api/v1/sweeps/{sweep['id']}").json()["state"] == "closed"


def test_pruning_waits_for_the_baseline_and_a_fair_delta(client):
    c, project = client
    pid = project["id"]
    made = _make(c, pid, name="patient", budget=3, params={"x": [1, 2, 3]},
                 objective={"metric": "score", "goal": "max"},
                 pruning={"min_trials": 2, "min_delta": 0.5})
    sweep = made.json()
    _finish(c, pid, sweep["id"], 1.0, 0)
    claimed = c.post(f"/api/v1/sweeps/{sweep['id']}/claim", json={}).json()["trial"]
    assert c.post(f"/api/v1/projects/{pid}/ingest/heartbeat",
                  json={"run": "runner", "data": {"score": 0.1}}).status_code == 204
    c.post(f"/api/v1/sweeps/{sweep['id']}/trials/{claimed['id']}",
           json={"state": "running", "run": "runner"})
    solo = next(row for row in c.get(f"/api/v1/sweeps/{sweep['id']}").json()["trials"]
                if row["id"] == claimed["id"])
    # One finished trial is below min_trials, so nothing is pruned yet.
    assert solo["state"] == "running"
    _finish(c, pid, sweep["id"], 1.0, 1)
    # 0.1 is 0.9 below the median 1.0, past the 0.5 tolerance.
    assert c.post(f"/api/v1/projects/{pid}/ingest/heartbeat",
                  json={"run": "runner", "data": {"score": 0.1}}).status_code == 204
    pruned = next(row for row in c.get(f"/api/v1/sweeps/{sweep['id']}").json()["trials"]
                  if row["id"] == claimed["id"])
    assert pruned["state"] == "canceled"


def test_pruning_needs_an_objective_and_a_sane_rule(client):
    c, project = client
    pid = project["id"]
    blind = _make(c, pid, name="blind", method="random", budget=3,
                  params={"x": [1, 2, 3]}, pruning={"min_trials": 2})
    assert blind.status_code == 400
    assert "objective" in blind.json()["detail"]
    silly = _make(c, pid, name="silly", method="random", budget=3,
                  params={"x": [1, 2, 3]},
                  objective={"metric": "score", "goal": "min"},
                  pruning={"min_trials": 0})
    assert silly.status_code == 400


def test_halving_promotes_the_best_trials_to_a_larger_budget(client):
    c, project = client
    pid = project["id"]
    made = _make(c, pid, name="halve", budget=4,
                 params={"x": [1, 2, 3, 4]},
                 objective={"metric": "score", "goal": "max"},
                 halving={"factor": 2, "rounds": 2, "start_resource": 5})
    assert made.status_code == 201, made.text
    sweep = made.json()
    assert sweep["spec"]["halving"] == {"factor": 2, "rounds": 2,
                                        "start_resource": 5, "scale": 2}
    assert all(trial["rung"] == 0 and trial["resource"] == 5
               for trial in sweep["trials"])
    for index, score in enumerate((0.1, 0.9, 0.3, 0.7)):
        _finish(c, pid, sweep["id"], score, index)
    after = c.get(f"/api/v1/sweeps/{sweep['id']}").json()
    promoted = [trial for trial in after["trials"] if trial["rung"] == 1]
    assert [trial["params"]["x"] for trial in promoted] == [2, 4]
    assert all(trial["resource"] == 10 for trial in promoted)
    assert after["state"] == "open"
    for index, (run_key, score) in enumerate((("w1", 0.2), ("w2", 0.8))):
        claimed = c.post(f"/api/v1/sweeps/{sweep['id']}/claim",
                         json={}).json()["trial"]
        assert claimed["rung"] == 1
        assert c.post(f"/api/v1/projects/{pid}/ingest/heartbeat",
                      json={"run": run_key, "data": {"score": score}}).status_code == 204
        done = c.post(f"/api/v1/sweeps/{sweep['id']}/trials/{claimed['id']}",
                      json={"state": "complete", "run": run_key})
        assert done.status_code == 200, done.text
    final = c.get(f"/api/v1/sweeps/{sweep['id']}").json()
    assert final["state"] == "closed"
    assert [trial["rung"] for trial in final["trials"]].count(1) == 2


def test_a_halving_trial_launches_at_its_rung_budget(client, monkeypatch):
    from spice_monitor.server import api

    c, project = client
    made = _make(c, project["id"], name="launch-halve", budget=2,
                 params={"x": [1, 2]},
                 objective={"metric": "score", "goal": "min"},
                 halving={"factor": 2, "rounds": 2, "start_resource": 7})

    async def fake_start(app, conn, project, job_id):
        return None

    monkeypatch.setattr(api.sweeps, "_start_runner", fake_start)
    sweep = made.json()
    launched = c.post(
        f"/api/v1/sweeps/{sweep['id']}/trials/{sweep['trials'][0]['id']}/launch",
        json={"spec": {"queue": ["exp"], "max_episodes": 40}})
    assert launched.status_code == 201, launched.text
    job = c.get(f"/api/v1/exec/jobs/{launched.json()['job']}").json()["job"]
    assert job["spec"]["max_episodes"] == 7


def test_halving_rules_are_validated(client):
    c, project = client
    pid = project["id"]
    blind = _make(c, pid, name="hb-blind", method="random", budget=3,
                  params={"x": [1, 2, 3]}, halving={"factor": 2})
    assert blind.status_code == 400
    assert "objective" in blind.json()["detail"]
    greedy = _make(c, pid, name="hb-greedy", method="random", budget=3,
                   params={"x": [1, 2, 3]},
                   objective={"metric": "score", "goal": "min"},
                   halving={"factor": 1})
    assert greedy.status_code == 400
    both = _make(c, pid, name="hb-both", method="random", budget=3,
                 params={"x": [1, 2, 3]},
                 objective={"metric": "score", "goal": "min"},
                 early_stop={"patience": 2}, halving={"factor": 2})
    assert both.status_code == 400
    live = _make(c, pid, name="hb-live", method="random", budget=3,
                 params={"x": [1, 2, 3]},
                 objective={"metric": "score", "goal": "min"},
                 pruning={"min_trials": 2}, halving={"factor": 2})
    assert live.status_code == 400
    bayes = _make(c, pid, name="hb-bayes", method="bayes", budget=6,
                  params={"x": list(range(20))},
                  objective={"metric": "score", "goal": "min"},
                  halving={"factor": 2})
    assert bayes.status_code == 400
    assert "bayes" in bayes.json()["detail"]
