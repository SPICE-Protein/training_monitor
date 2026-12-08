# SPDX-License-Identifier: AGPL-3.0-or-later

"""The MCP layer is a client of the HTTP API, so these tests replace its one
request function and check what the tools send and return."""

import pytest

pytest.importorskip("mcp")

from spice_monitor import cli, mcp_server  # noqa: E402

PROJECT = {"id": "p1", "slug": "posttrain", "name": "Post-Train",
           "kind": "generic", "description": ""}
RUNS = [
    {"id": "r1", "key": "3bh0", "name": "3BH0", "state": "running",
     "adapter": "spice-state", "updated_at": 2.0, "created_at": 1.0,
     "archived": None, "summary": '{"episodes": 4, "best_q": 0.81}'},
    {"id": "r2", "key": "1rwr", "name": "1RWR", "state": "done",
     "adapter": "spice-state", "updated_at": 1.0, "created_at": 0.5,
     "archived": None, "summary": {"episodes": 20}},
]


class FakeAPI:
    """Records every call and answers the handful of routes these tools use."""

    def __init__(self):
        self.calls = []
        self.logs = ""

    async def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        if path == "/api/v1/projects":
            return {"projects": [PROJECT]}
        if path == "/api/v1/projects/p1/runs":
            return {"runs": RUNS}
        if path == "/api/v1/runs/r1":
            return {"run": RUNS[0], "keys": ["q", "episodes"]}
        if path == "/api/v1/runs/r1/metrics?keys=q&max_points=500":
            return {"series": {"q": [[1, 0.5]]}}
        if path.startswith("/api/v1/projects/p1/logs"):
            return {"text": self.logs}
        if path == "/api/v1/projects/p1/exec/jobs":
            return {"job": {"id": "j1"}}
        if path == "/api/v1/exec/jobs/j1/actions":
            return {"job": {"id": "j1", "status": "cancelled"}}
        if path.startswith("/api/v1/projects/p1/series"):
            return {"series": {"r1": {"q": [[1, 0.5]]}}}
        if path == "/api/v1/runs/r1/reproduce":
            return {"reproduce": {"command": "python train.py"}}
        if path == "/api/v1/artifacts/a1/stage":
            return {"stage": "production"}
        if path.startswith("/api/v1/artifacts/a1/model-card"):
            return {"markdown": "# Model Card"}
        if path == "/api/v1/deployments/d1/drift":
            return {"status": "drifted", "score": 0.4}
        if path.startswith("/api/v1/llm/eval-runs/e1/slices"):
            return {"slices": {"math": {"pass_rate": 1.0}}}
        if path == "/api/v1/tasks/t1":
            return {"id": "t1", "status": "done"}
        raise AssertionError(f"unexpected request {method} {path}")


@pytest.fixture
def api(monkeypatch):
    fake = FakeAPI()
    monkeypatch.setattr(mcp_server, "_request", fake)
    return fake


@pytest.mark.asyncio
async def test_list_runs_decodes_summary_and_filters_by_state(api):
    out = await mcp_server.list_runs("posttrain", state="running")
    assert out["project"] == "posttrain"
    assert [item["key"] for item in out["runs"]] == ["3bh0"]
    assert out["runs"][0]["summary"] == {"episodes": 4, "best_q": 0.81}
    assert "id" in out["runs"][0] and "created_at" in out["runs"][0]


@pytest.mark.asyncio
async def test_list_runs_clamps_the_limit(api):
    out = await mcp_server.list_runs("posttrain", limit=0)
    assert len(out["runs"]) == 1


@pytest.mark.asyncio
async def test_unknown_project_is_a_clear_error(api):
    with pytest.raises(mcp_server.MonitorError, match="no project"):
        await mcp_server.list_runs("nope")


@pytest.mark.asyncio
async def test_health_reads_heartbeat_and_session_from_the_log(api):
    api.logs = "\n".join([
        "[2026-12-01 12:00:18] state dataset versioned: 3bh0: session 7 start",
        "[2026-12-01 12:02:22] kernel status: running",
    ])
    out = await mcp_server.health("posttrain")
    assert out["runs"] == {"running": 1, "done": 1}
    assert out["current"]["key"] == "3bh0"
    assert out["supervisor"] == {"last_heartbeat": "2026-12-01 12:02:22",
                                 "kernel": "running", "session_tag": "3bh0",
                                 "session_no": 7}


@pytest.mark.asyncio
async def test_start_job_lowercases_the_queue_and_keeps_overrides(api):
    await mcp_server.start_job("posttrain", ["3BH0", "1rwr"],
                               max_episodes=10, overrides={"seed": 3})
    method, path, body = api.calls[-1]
    assert (method, path) == ("POST", "/api/v1/projects/p1/exec/jobs")
    assert body == {"spec": {"targets": ["3bh0", "1rwr"], "max_steps": 10,
                             "max_hours": 10.5, "overrides": {"seed": 3}}}


@pytest.mark.asyncio
async def test_cancel_job_posts_the_cancel_action(api):
    await mcp_server.cancel_job("j1")
    assert api.calls[-1] == (
        "POST", "/api/v1/exec/jobs/j1/actions", {"action": "cancel"})


@pytest.mark.asyncio
async def test_tail_log_passes_name_tag_and_lines(api):
    await mcp_server.tail_log("posttrain", name="train", tag="3bh0", lines=7)
    assert api.calls[-1][1] == (
        "/api/v1/projects/p1/logs?name=train&lines=7&tag=3bh0")


def test_cli_runs_sync_mcp_command_without_asyncio(monkeypatch):
    """`spice-monitor mcp` owns its loop, so main must not wrap it."""
    seen = []

    def fake_main():
        seen.append(1)

    monkeypatch.setattr(mcp_server, "main", fake_main)
    assert cli.main(["mcp"]) == 0
    assert seen == [1]


@pytest.mark.asyncio
async def test_extended_mlops_tools_resources_and_prompts(api):
    cmp_out = await mcp_server.compare_runs("posttrain", ["3bh0", "1rwr"], keys="q")
    assert "series" in cmp_out

    repro = await mcp_server.reproduce_run("posttrain", "3bh0")
    assert repro["reproduce"]["command"] == "python train.py"

    promoted = await mcp_server.promote_artifact("a1", "production", note="lgtm")
    assert promoted["stage"] == "production"

    card = await mcp_server.get_model_card("a1")
    assert "Model Card" in card["markdown"]

    drift = await mcp_server.check_deployment_drift("d1", score=0.4, threshold=0.2)
    assert drift["status"] == "drifted"

    slices = await mcp_server.get_eval_slices("e1")
    assert slices["slices"]["math"]["pass_rate"] == 1.0

    task = await mcp_server.update_task("t1", status="done")
    assert task["status"] == "done"

    res = await mcp_server.resource_projects()
    assert "posttrain" in res

    prompt = mcp_server.diagnose_run("posttrain", "3bh0")
    assert "sys/gpu0/util" in prompt