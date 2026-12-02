# SPDX-License-Identifier: AGPL-3.0-or-later

"""Patrol reads the monitor's job state, not the retired supervisor log."""

import importlib.util
import pathlib
import time
from types import SimpleNamespace

TOOL = pathlib.Path(__file__).parents[1] / "tools" / "patrol.py"
spec = importlib.util.spec_from_file_location("patrol", TOOL)
patrol = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patrol)

PROJECT = {"id": "p", "slug": "posttrain", "name": "Posttrain"}
RUNS = {"runs": [
    {"key": "1hyq", "state": "done", "summary": {"episodes": 20}},
    {"key": "3bh0", "state": "running", "summary": {"episodes": 3}},
    {"key": "3upd", "state": "queued", "summary": {"episodes": 0}},
]}


def _args():
    return SimpleNamespace(url="http://monitor", token="t",
                           project="posttrain", ssh="")


def _serve(monkeypatch, job=None, detail=None):
    table = {
        "/api/v1/health": {"service": "spice-monitor"},
        "/api/v1/projects": {"projects": [PROJECT]},
        "/api/v1/projects/p/runs": RUNS,
        "/api/v1/projects/p/exec/jobs": {"jobs": [job] if job else []},
    }
    if detail is not None:
        table[f"/api/v1/exec/jobs/{job['id']}"] = detail
    monkeypatch.setattr(patrol, "get",
                        lambda url, token, path: table[path])


def test_a_failed_job_is_the_alert(monkeypatch, capsys):
    _serve(monkeypatch, job={"id": "j1", "state": "failed",
                             "error": "kaggle package is not installed",
                             "spec": {"queue": ["3bh0"]}})
    assert patrol.patrol(_args()) == 1
    out = capsys.readouterr().out
    assert "ALERT last exec job failed: kaggle package is not installed" in out


def test_a_running_job_in_budget_is_healthy(monkeypatch, capsys):
    job = {"id": "j2", "state": "running", "spec": {
        "queue": ["3bh0", "3upd"], "current": "3bh0"}}
    detail = {"job": job, "sessions": [
        {"state": "running", "started_at": time.time() - 2 * 3600}]}
    _serve(monkeypatch, job=job, detail=detail)
    assert patrol.patrol(_args()) == 0
    out = capsys.readouterr().out
    assert "JOB j2 running, current 3bh0, 2 in queue" in out
    assert "SESSION running, 2.0 h elapsed" in out
    assert "OK all checks passed" in out


def test_a_session_past_its_budget_is_an_alert(monkeypatch, capsys):
    job = {"id": "j3", "state": "running", "spec": {
        "queue": ["3bh0"], "current": "3bh0"}}
    detail = {"job": job, "sessions": [
        {"state": "running", "started_at": time.time() - 12 * 3600}]}
    _serve(monkeypatch, job=job, detail=detail)
    assert patrol.patrol(_args()) == 1
    assert "without a harvest" in capsys.readouterr().out


def test_a_stray_supervisor_is_an_alert(monkeypatch, capsys):
    job = {"id": "j4", "state": "running", "spec": {"queue": ["3bh0"]}}
    _serve(monkeypatch, job=job, detail={"job": job, "sessions": []})
    monkeypatch.setattr(patrol, "host_check", lambda host: {
        "mem_free_mb": 900, "disk_free_mb": 9000,
        "monitor": "active", "supervisors": 1})
    args = _args()
    args.ssh = "root@box"
    assert patrol.patrol(args) == 1
    assert "supervisor.py process is running" in capsys.readouterr().out
