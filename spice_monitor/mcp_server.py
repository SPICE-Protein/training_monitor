# SPDX-License-Identifier: AGPL-3.0-or-later

"""MCP server: the monitor's HTTP API as tools an agent can call.

The server is a client of the same API the browser uses, so tokens, scopes,
project membership and the audit trail apply unchanged. Nothing here reads
the database directly.

    SPICE_MONITOR_URL=http://monitor.example.org:8080 \
    SPICE_MONITOR_TOKEN=spice_... \
    spice-monitor mcp

It speaks stdio, which is what desktop agents start. A client config looks
like this:

    {"mcpServers": {"spice-monitor": {
        "command": "spice-monitor", "args": ["mcp"],
        "env": {"SPICE_MONITOR_URL": "http://monitor.example.org:8080",
                "SPICE_MONITOR_TOKEN": "spice_..."}}}}

`SPICE_MONITOR_PROJECT` sets the default project for tools that take one.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any
from urllib.parse import quote

import httpx
from mcp.server.mcpserver import MCPServer

BASE = os.environ.get("SPICE_MONITOR_URL", "http://127.0.0.1:8080")
TOKEN = os.environ.get("SPICE_MONITOR_TOKEN", "")
DEFAULT_PROJECT = os.environ.get("SPICE_MONITOR_PROJECT", "")

BEAT = re.compile(r"^\[([\d: -]{19})\] kernel status: (\w+)")
SESSION = re.compile(r"([^:\s]+): session (\d+) start")


class MonitorError(RuntimeError):
    pass


async def _request(method: str, path: str, body: Any = None) -> Any:
    headers = {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}
    async with httpx.AsyncClient(base_url=BASE.rstrip("/"), headers=headers,
                                 timeout=30.0) as http:
        response = await http.request(method, path, json=body)
    if response.status_code >= 400:
        try:
            detail = response.json().get("detail")
        except ValueError:
            detail = response.text[:200]
        raise MonitorError(f"{method} {path} -> {response.status_code}: {detail}")
    if not response.content:
        return {}
    return response.json()


async def _project(name: str) -> dict:
    wanted = (name or DEFAULT_PROJECT).strip()
    projects = (await _request("GET", "/api/v1/projects"))["projects"]
    if not wanted:
        raise MonitorError("pass a project, or set SPICE_MONITOR_PROJECT")
    for project in projects:
        if wanted in (project["slug"], project["id"], project["name"]):
            return project
    raise MonitorError(f"no project {wanted!r} visible to this token")


async def _run(project: str, run: str) -> dict:
    found = await _project(project)
    runs = (await _request(
        "GET", f"/api/v1/projects/{found['id']}/runs"))["runs"]
    for item in runs:
        if run in (item["key"], item["id"], item.get("name")):
            return {**item, "project_id": found["id"],
                    "project_slug": found["slug"]}
    raise MonitorError(f"no run {run!r} in project {found['slug']}")


def _summary(run: dict) -> dict:
    summary = run.get("summary") or {}
    if isinstance(summary, str):
        try:
            summary = json.loads(summary)
        except ValueError:
            summary = {}
    return summary


server = MCPServer(
    "spice-monitor",
    instructions=("Training-monitor operations. Read runs, metrics and logs; "
                  "start or cancel executor jobs. Every call goes through the "
                  "monitor's API and is limited by the token's scopes."))


@server.tool()
async def list_projects() -> dict:
    """Projects the token can see, with id, slug, name, kind and description."""
    return await _request("GET", "/api/v1/projects")


@server.tool()
async def list_runs(project: str, state: str = "", limit: int = 50) -> dict:
    """Runs in a project, newest first.

    project: slug or id. state: keep only one state, e.g. running, done,
    queued, failed. summary is decoded so an agent can read the fields the
    project publishes without parsing a JSON string.
    """
    found = await _project(project)
    runs = (await _request(
        "GET", f"/api/v1/projects/{found['id']}/runs"))["runs"]
    if state:
        runs = [item for item in runs if item.get("state") == state]
    keep = ("id", "key", "name", "state", "adapter", "updated_at",
            "created_at", "archived")
    return {"project": found["slug"], "runs": [
        {**{key: item.get(key) for key in keep}, "summary": _summary(item)}
        for item in runs[:max(1, min(limit, 500))]]}


@server.tool()
async def get_run(project: str, run: str) -> dict:
    """One run by key (e.g. 3bh0) or id: every column, decoded summary, and
    the metric keys it holds."""
    item = await _run(project, run)
    detail = await _request("GET", f"/api/v1/runs/{item['id']}")
    return {"run": {**detail["run"], "summary": _summary(detail["run"])},
            "keys": detail["keys"], "project": item["project_slug"]}


@server.tool()
async def get_metrics(project: str, run: str, keys: str = "",
                      max_points: int = 500) -> dict:
    """Metric series for one run.

    keys: comma-separated metric names; empty returns every key. max_points
    downsamples each series server-side.
    """
    item = await _run(project, run)
    wanted = quote(keys, safe=",")
    query = f"?keys={wanted}&max_points={max(10, min(max_points, 5000))}"
    return await _request("GET", f"/api/v1/runs/{item['id']}/metrics{query}")


@server.tool()
async def tail_log(project: str, name: str = "supervisor", tag: str = "",
                   lines: int = 200) -> dict:
    """Tail a log the monitor can see. name is supervisor or train; tag picks
    a run for the train log."""
    found = await _project(project)
    query = f"?name={name}&lines={max(1, min(lines, 2000))}"
    if tag:
        query += f"&tag={quote(tag, safe='')}"
    return await _request(
        "GET", f"/api/v1/projects/{found['id']}/logs{query}")


@server.tool()
async def health(project: str) -> dict:
    """Supervisor liveness and progress for a project.

    Reads the run states plus the last kernel heartbeat and session start from
    the supervisor log. This is the cheap check to run before anything else.
    """
    found = await _project(project)
    runs = (await _request(
        "GET", f"/api/v1/projects/{found['id']}/runs"))["runs"]
    counts: dict[str, int] = {}
    current = None
    for item in runs:
        counts[item.get("state") or "?"] = counts.get(item.get("state") or "?", 0) + 1
        if item.get("state") == "running":
            current = {"key": item["key"], "summary": _summary(item)}
    log = (await _request(
        "GET", f"/api/v1/projects/{found['id']}/logs"
        f"?name=supervisor&lines=2000"))["text"]
    beat = status = session = None
    tag = ""
    for line in log.splitlines():
        if (match := BEAT.match(line)):
            beat, status = match.group(1), match.group(2)
        elif (match := SESSION.search(line)):
            tag, session = match.group(1), int(match.group(2))
    return {"project": found["slug"], "runs": counts, "current": current,
            "supervisor": {"last_heartbeat": beat, "kernel": status,
                           "session_tag": tag, "session_no": session}}


@server.tool()
async def list_jobs(project: str) -> dict:
    """Executor jobs recorded for a project, newest first."""
    found = await _project(project)
    return await _request("GET", f"/api/v1/projects/{found['id']}/exec/jobs")


@server.tool()
async def start_job(project: str, targets: list[str] | None = None,
                    max_steps: int = 40, max_hours: float = 10.5,
                    overrides: dict | None = None,
                    queue: list[str] | None = None,
                    max_episodes: int = 0) -> dict:
    """Start an executor job that works through a list of run keys.

    Needs the exec scope. `targets` is the run-key order, e.g. ["run-a",
    "run-b"]. `queue` and `max_episodes` are the older names and still work.
    The job uses the project's configured adapter.
    """
    found = await _project(project)
    keys = targets if targets is not None else (queue or [])
    spec = {"targets": [str(item).lower() for item in keys],
            "max_steps": int(max_episodes or max_steps),
            "max_hours": float(max_hours)}
    if overrides:
        spec["overrides"] = overrides
    return await _request(
        "POST", f"/api/v1/projects/{found['id']}/exec/jobs", {"spec": spec})


@server.tool()
async def cancel_job(job_id: str) -> dict:
    """Cancel one executor job. Needs the exec scope."""
    return await _request(
        "POST", f"/api/v1/exec/jobs/{job_id}/actions",
        {"action": "cancel"})


def main() -> None:
    if not TOKEN:
        raise SystemExit("SPICE_MONITOR_TOKEN is not set")
    server.run("stdio")


if __name__ == "__main__":
    main()