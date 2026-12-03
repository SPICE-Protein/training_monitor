# SPDX-License-Identifier: AGPL-3.0-or-later

import asyncio
import json
import os
import time

from sqlalchemy import select

from spice_monitor.exec.executor import JobRunner
from spice_monitor.exec.flow.defaults import failed_flow, harvest_flow
from spice_monitor.exec.state_store import LocalStateStore
from spice_monitor.profiles.spice.state import merge_harvest, read_latest
from spice_monitor.store import db, sweeps
from spice_monitor.store.models import (ExecJob, Org, Project, Run, RunSession)

from sync_store import add, fetch, first, update


def _flows():
    return {"harvest.done": json.loads(harvest_flow()),
            "session.failed": json.loads(failed_flow())}


class FakeAdapter:
    """Plays a fixed list of statuses and hands back a checkpoint each time."""

    name = "fake"
    capabilities = frozenset({"push", "status", "output"})

    def __init__(self, statuses, next_eps):
        self.statuses = statuses
        self.next_eps = next_eps
        self.pushed = 0
        self.canceled = 0

    def cancel(self, external_id=""):
        self.canceled += 1

    def probe(self):
        return {}

    def push(self, spec):
        self.pushed += 1
        return f"ext{self.pushed}"

    def status(self, external_id=""):
        return self.statuses[min(self.pushed, len(self.statuses)) - 1]

    def output(self, external_id, pattern, dest):
        ep = self.next_eps[min(self.pushed, len(self.next_eps)) - 1]
        if ep is None:
            return []
        ckpt = os.path.join(dest, "state", "checkpoints", "posttrain")
        os.makedirs(ckpt, exist_ok=True)
        with open(os.path.join(ckpt, "latest.json"), "w") as f:
            json.dump({"tag": "1hyq", "next_episode": ep}, f)
        return [ckpt]


def _runner(tmp_path, adapter, spec=None):
    db_path = str(tmp_path / "m.db")
    from spice_monitor.store.db import init_sync
    init_sync(db_path)
    add(db_path, Org, id="o", slug="o", name="o", created_at=0)
    add(db_path, Project, id="p", org_id="o", slug="p", name="p",
        kind="spice-posttrain", config="{}", created_at=0)
    add(db_path, ExecJob, id="j", project_id="p", state="queued",
        spec=json.dumps(spec or {"queue": ["1hyq"], "max_episodes": 2}),
        created_at=0, updated_at=0)
    build = tmp_path / "build"
    config = {"source": {"build_dir": str(build)},
              "policy": {"backoff_base_s": 0}}
    notes = []
    runner = JobRunner(db_path, "p", "j", adapter,
                       LocalStateStore(str(build / "state")), config, _flows(),
                       poll_s=0, logger=notes.append,
                       profile="spice-posttrain")
    return runner, db_path, build, notes


def _job(db_path):
    row = first(db_path, select(ExecJob.state, ExecJob.error)
                .where(ExecJob.id == "j"))
    return row["state"], row["error"]


async def _new_sweep(db_path):
    async with db.connect(db_path) as conn:
        sweep = await sweeps.create(conn, "p", "grid", {"params": {"lr": [0.1]}})
        await conn.commit()
        return sweep


async def _read_sweep(db_path, sweep_id):
    async with db.connect(db_path) as conn:
        return await sweeps.get(conn, sweep_id)


def test_two_harvests_reach_max_episodes_and_finish(tmp_path):
    adapter = FakeAdapter(["complete", "complete"], [1, 2])
    runner, db_path, build, notes = _runner(tmp_path, adapter)
    asyncio.run(runner.run())
    assert _job(db_path)[0] == "done"
    assert adapter.pushed == 2
    latest = read_latest(str(build / "state"))
    assert latest["next_episode"] == 2
    assert not (build / "harvest" / "1hyq_s01").exists()   # merged, then removed
    rows = fetch(db_path, select(RunSession.state, RunSession.session_state))
    assert [r["session_state"] for r in rows] == ["merged", "merged"]


def test_a_run_that_already_reached_the_target_is_not_trained_again(tmp_path):
    adapter = FakeAdapter(["complete"], [1])
    runner, db_path, build, notes = _runner(
        tmp_path, adapter, {"queue": ["1hyq"], "max_episodes": 2})
    add(db_path, Run, id="r", project_id="p", key="1hyq", name="1hyq",
        state="done", created_at=0, updated_at=0,
        summary=json.dumps({"episodes": 2, "complete": True}))
    asyncio.run(runner.run())
    assert _job(db_path)[0] == "done"
    assert adapter.pushed == 0
    assert any("already reached 2 episodes" in note for note in notes)


def test_a_session_left_by_a_dead_runner_is_adopted(tmp_path):
    adapter = FakeAdapter(["complete"], [2])
    spec = {"queue": ["1hyq"], "max_episodes": 2,
            "session": {"id": "s1", "external": "ext9", "protein": "1hyq",
                        "attempt": 1, "failures": 0,
                        "started_at": time.time()}}
    runner, db_path, build, notes = _runner(tmp_path, adapter, spec)
    add(db_path, Run, id="r", project_id="p", key="1hyq", name="1hyq",
        state="running", created_at=0, updated_at=0, summary="{}")
    add(db_path, RunSession, id="s1", run_id="r", adapter="fake",
        external_id="ext9", state="running", started_at=time.time())
    asyncio.run(runner.run())
    assert adapter.pushed == 0
    assert _job(db_path)[0] == "done"
    assert read_latest(str(build / "state"))["next_episode"] == 2
    rows = fetch(db_path, select(RunSession.state, RunSession.session_state))
    assert [(r["state"], r["session_state"]) for r in rows] == [
        ("complete", "merged")]


def test_an_adopted_session_is_waited_on_instead_of_replaced(tmp_path):
    class Waiting(FakeAdapter):
        def __init__(self):
            super().__init__(["running", "running", "complete"], [2])

        def status(self, external_id=""):
            return self.statuses.pop(0) if len(self.statuses) > 1 else "complete"

    adapter = Waiting()
    spec = {"queue": ["1hyq"], "max_episodes": 2,
            "session": {"id": "s1", "external": "ext9", "protein": "1hyq",
                        "attempt": 1, "failures": 0,
                        "started_at": time.time()}}
    runner, db_path, build, notes = _runner(tmp_path, adapter, spec)
    add(db_path, Run, id="r", project_id="p", key="1hyq", name="1hyq",
        state="running", created_at=0, updated_at=0, summary="{}")
    add(db_path, RunSession, id="s1", run_id="r", adapter="fake",
        external_id="ext9", state="running", started_at=time.time())
    asyncio.run(runner.run())
    assert adapter.pushed == 0
    assert _job(db_path)[0] == "done"
    assert read_latest(str(build / "state"))["next_episode"] == 2


def test_a_per_run_env_manifest_reaches_job_json(tmp_path):
    manifest = tmp_path / "env.json"
    manifest.write_text(json.dumps({"1hyq": {
        "ph": 5.6, "temp": 291.0, "ionic": 0.2,
        "source": {"ph": "pdb_field"}, "fallback": []}}))
    adapter = FakeAdapter(["complete"], [2])
    runner, db_path, build, notes = _runner(tmp_path, adapter)
    runner.config["exec"] = {"env_manifest": str(manifest)}
    asyncio.run(runner.run())
    with open(build / "state" / "job.json", encoding="utf-8") as f:
        job = json.load(f)
    assert job["env"] == {"ph": 5.6, "temp": 291.0, "ionic": 0.2,
                          "source": {"ph": "pdb_field"}, "fallback": []}


def test_a_session_heartbeat_reaches_job_json(tmp_path):
    secret = tmp_path / "ingest_token"
    secret.write_text("spice_ingest_secret\n")
    adapter = FakeAdapter(["complete"], [2])
    runner, db_path, build, notes = _runner(tmp_path, adapter)
    runner.config["exec"] = {
        "heartbeat_url": "https://m.example/api/v1/projects/p/ingest/session",
        "heartbeat_token_file": str(secret)}
    asyncio.run(runner.run())
    with open(build / "state" / "job.json", encoding="utf-8") as f:
        job = json.load(f)
    assert job["heartbeat_url"] == (
        "https://m.example/api/v1/projects/p/ingest/session")
    assert job["heartbeat_token"] == "spice_ingest_secret"


def test_a_sweep_trial_follows_the_job_to_completion(tmp_path):
    adapter = FakeAdapter(["complete"], [1])
    runner, db_path, _, _ = _runner(tmp_path, adapter,
                                    {"queue": ["1hyq"], "max_episodes": 1})
    created = asyncio.run(_new_sweep(db_path))
    trial = created["trials"][0]
    link = {"sweep_id": created["id"], "trial_id": trial["id"]}
    spec = dict(runner.spec or {"queue": ["1hyq"], "max_episodes": 1})
    spec["sweep"] = link
    update(db_path, ExecJob, {"spec": json.dumps(spec)}, ExecJob.id == "j")
    asyncio.run(runner.run())
    got = asyncio.run(_read_sweep(db_path, created["id"]))
    assert got["trials"][0]["state"] == "complete"
    assert got["trials"][0]["run_id"]
    assert got["state"] == "closed"


def test_a_canceled_job_stops_the_session_instead_of_retrying(tmp_path):
    adapter = FakeAdapter(["running"], [1])
    runner, db_path, _, _ = _runner(tmp_path, adapter,
                                    {"queue": ["1hyq"], "max_episodes": 2})

    async def cancel_once_running():
        while _job(db_path)[0] != "running":
            await asyncio.sleep(0)
        update(db_path, ExecJob, {"state": "canceled"}, ExecJob.id == "j")

    async def both():
        await asyncio.gather(runner.run(), cancel_once_running())

    asyncio.run(both())
    assert _job(db_path)[0] == "canceled"
    assert adapter.canceled == 1
    assert adapter.pushed == 1


def test_a_crashed_session_retries_then_stops(tmp_path):
    adapter = FakeAdapter(["error"] * 3, [None] * 3)
    runner, db_path, _, notes = _runner(tmp_path, adapter)
    asyncio.run(runner.run())
    assert _job(db_path)[0] == "stopped"
    assert adapter.pushed == 3
    rows = fetch(db_path, select(RunSession.state, RunSession.session_state))
    assert [r["state"] for r in rows] == ["error", "error", "error"]
    assert [r["session_state"] for r in rows] == ["no checkpoint in output"] * 3
    assert any("1hyq session 3" in n for n in notes)


def test_merge_refuses_a_checkpoint_that_is_not_ahead(tmp_path):
    state = tmp_path / "state"
    stale = tmp_path / "stale"
    for root, ep in ((state, 7), (stale, 5)):
        ckpt = root / "checkpoints" / "posttrain"
        ckpt.mkdir(parents=True)
        (ckpt / "latest.json").write_text(json.dumps({"tag": "1hyq",
                                                      "next_episode": ep}))
    out = merge_harvest(str(stale), str(state))
    assert not out["merged"]
    assert out["next_episode"] == 7
    assert "not ahead" in out["reason"]
    assert read_latest(str(state))["next_episode"] == 7


def test_merge_keeps_the_buffer_when_the_harvest_has_none(tmp_path):
    state = tmp_path / "state"
    harvest = tmp_path / "harvest"
    for root, ep, has_buffer in ((state, 3, True), (harvest, 4, False)):
        ckpt = root / "checkpoints" / "posttrain"
        ckpt.mkdir(parents=True)
        (ckpt / "latest.json").write_text(json.dumps({"tag": "1hyq",
                                                      "next_episode": ep}))
        if has_buffer:
            (ckpt / "buffer.npz").write_bytes(b"replay")
    out = merge_harvest(str(harvest), str(state))
    assert out["merged"] and out["next_episode"] == 4
    assert (state / "checkpoints" / "posttrain" / "buffer.npz").read_bytes() == b"replay"