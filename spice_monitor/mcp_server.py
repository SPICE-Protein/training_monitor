# SPDX-License-Identifier: AGPL-3.0-or-later

"""MCP server: the monitor's HTTP API as tools, resources and prompts.

Supports both local `stdio` (`spice-monitor mcp`) and remote Streamable HTTP
mounted on the monitor server (`/mcp`, authenticated per-request via Bearer
token). Every call goes through the monitor's API so tokens, scopes, project
membership and the audit trail apply unchanged.
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import time
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from mcp.server.mcpserver import MCPServer

BASE = os.environ.get("SPICE_MONITOR_URL", "http://127.0.0.1:8080")
TOKEN = os.environ.get("SPICE_MONITOR_TOKEN", "")
DEFAULT_PROJECT = os.environ.get("SPICE_MONITOR_PROJECT", "")

BEAT = re.compile(r"^\[([\d: -]{19})\] kernel status: (\w+)")
SESSION = re.compile(r"([^:\s]+): session (\d+) start")

_ctx_token: contextvars.ContextVar[str] = contextvars.ContextVar("mcp_token", default="")
_ctx_app: contextvars.ContextVar[Any] = contextvars.ContextVar("mcp_app", default=None)
_READ_CACHE: dict[tuple[int, str, str], tuple[float, Any]] = {}
_CACHE_TTL = 5.0


class MonitorError(RuntimeError):
    pass


async def _call_asgi(app, method: str, raw_path: str, token: str,
                     body: Any = None) -> tuple[int, bytes]:
    parsed = urlsplit(raw_path)
    payload = json.dumps(body).encode("utf-8") if body is not None else b""
    headers: list[tuple[bytes, bytes]] = [(b"accept", b"application/json")]
    if token:
        headers.append((b"authorization", f"Bearer {token}".encode("latin-1")))
    if body is not None:
        headers.append((b"content-type", b"application/json"))
        headers.append((b"content-length", str(len(payload)).encode("latin-1")))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": parsed.path,
        "raw_path": parsed.path.encode("latin-1"),
        "query_string": parsed.query.encode("latin-1"),
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 0),
        "server": ("internal", 80),
    }
    status_code = 500
    chunks: list[bytes] = []
    sent_body = False

    async def receive():
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": payload, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = int(message["status"])
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body") or b"")

    await app(scope, receive, send)
    return status_code, b"".join(chunks)


async def _request(method: str, path: str, body: Any = None) -> Any:
    token = _ctx_token.get() or TOKEN
    app = _ctx_app.get()
    if app is not None:
        status, raw = await _call_asgi(app, method, path, token, body)
        if status >= 400:
            try:
                detail = json.loads(raw).get("detail")
            except Exception:
                detail = raw.decode("utf-8", "replace")[:200]
            raise MonitorError(f"{method} {path} -> {status}: {detail}")
        return json.loads(raw) if raw else {}

    headers = {"Authorization": f"Bearer {token}"} if token else {}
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


async def _cached_get(path: str) -> Any:
    token = _ctx_token.get() or TOKEN
    key = (id(_request), token, path)
    now = time.monotonic()
    hit = _READ_CACHE.get(key)
    if hit is not None and hit[0] > now:
        return hit[1]
    data = await _request("GET", path)
    _READ_CACHE[key] = (now + _CACHE_TTL, data)
    return data


async def _project(name: str) -> dict:
    wanted = (name or DEFAULT_PROJECT).strip()
    projects = (await _cached_get("/api/v1/projects"))["projects"]
    if not wanted:
        raise MonitorError("pass a project, or set SPICE_MONITOR_PROJECT")
    for project in projects:
        if wanted in (project["slug"], project["id"], project["name"]):
            return project
    raise MonitorError(f"no project {wanted!r} visible to this token")


async def _run(project: str, run: str) -> dict:
    found = await _project(project)
    runs = (await _cached_get(
        f"/api/v1/projects/{found['id']}/runs"))["runs"]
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
    instructions=(
        "SPICE Training Monitor MLOps control plane. Inspect runs, metrics, "
        "hardware telemetry, logs, artifacts, model cards, datasets, "
        "deployments/drift, sweeps, run DAGs, flows, eval slices and tasks; "
        "start/cancel jobs, reproduce runs, promote models and annotate findings."
    ),
)


# ------------------------------------------------------------------ runs & metrics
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
            "keys": detail["keys"],
            "group_runs": detail.get("group_runs", []),
            "project": item["project_slug"]}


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
async def compare_runs(project: str, runs: list[str], keys: str = "",
                       max_points: int = 300) -> dict:
    """Compare metric series across multiple run keys or ids."""
    found = await _project(project)
    resolved: list[str] = []
    for r in runs:
        item = await _run(found["id"], r)
        resolved.append(item["id"])
    q_runs = quote(",".join(resolved), safe=",")
    q_keys = quote(keys, safe=",")
    pts = max(10, min(max_points, 2000))
    return await _request(
        "GET",
        f"/api/v1/projects/{found['id']}/series?runs={q_runs}&keys={q_keys}&max_points={pts}",
    )


@server.tool()
async def reproduce_run(project: str, run: str, run_key: str = "") -> dict:
    """Build a reproducible job spec (command, git commit/patch, env, seed) from a run."""
    item = await _run(project, run)
    body = {"run_key": run_key} if run_key else {}
    return await _request("POST", f"/api/v1/runs/{item['id']}/reproduce", body)


@server.tool()
async def annotate_run(project: str, run: str, text: str,
                       step: float | None = None, kind: str = "note") -> dict:
    """Attach an annotation/finding to a run."""
    item = await _run(project, run)
    body: dict[str, Any] = {"text": text, "kind": kind}
    if step is not None:
        body["step"] = float(step)
    return await _request("POST", f"/api/v1/runs/{item['id']}/annotations", body)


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


# ------------------------------------------------------------------ execution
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


@server.tool()
async def list_sweeps(project: str) -> dict:
    """Hyperparameter sweeps in a project."""
    found = await _project(project)
    return await _request("GET", f"/api/v1/projects/{found['id']}/sweeps")


@server.tool()
async def list_flows(project: str) -> dict:
    """Automation flows configured for a project."""
    found = await _project(project)
    return await _request("GET", f"/api/v1/projects/{found['id']}/flows")


@server.tool()
async def list_run_graphs(project: str) -> dict:
    """Run DAG definitions in a project."""
    found = await _project(project)
    return await _request("GET", f"/api/v1/projects/{found['id']}/graphs")


@server.tool()
async def start_run_graph(graph_id: str) -> dict:
    """Trigger a run DAG execution by graph id."""
    return await _request("POST", f"/api/v1/graphs/{graph_id}/runs", {})


# ------------------------------------------------------------------ assets & serving
@server.tool()
async def list_artifacts(project: str, kind: str = "") -> dict:
    """Artifacts registered in a project, optionally filtered by kind."""
    found = await _project(project)
    q = f"?kind={quote(kind)}" if kind else ""
    return await _request("GET", f"/api/v1/projects/{found['id']}/artifacts{q}")


@server.tool()
async def promote_artifact(artifact_id: str, stage: str,
                           note: str = "") -> dict:
    """Transition an artifact version stage (candidate, staging, production, archived)."""
    return await _request(
        "POST", f"/api/v1/artifacts/{artifact_id}/stage",
        {"stage": stage, "note": note})


@server.tool()
async def get_model_card(artifact_id: str, format: str = "md") -> dict:
    """Generate a Model Card (markdown or json) for an artifact version."""
    return await _request(
        "GET", f"/api/v1/artifacts/{artifact_id}/model-card?format={quote(format)}")


@server.tool()
async def list_datasets(project: str) -> dict:
    """Registered datasets in a project."""
    found = await _project(project)
    return await _request("GET", f"/api/v1/projects/{found['id']}/datasets")


@server.tool()
async def list_deployments(project: str) -> dict:
    """Model serving deployments in a project."""
    found = await _project(project)
    return await _request("GET", f"/api/v1/projects/{found['id']}/deployments")


@server.tool()
async def check_deployment_drift(deployment_id: str, metric: str = "psi",
                                 expected: list[float] | None = None,
                                 actual: list[float] | None = None,
                                 score: float | None = None,
                                 threshold: float = 0.2) -> dict:
    """Run and record a drift check for a model deployment."""
    body: dict[str, Any] = {"metric": metric, "threshold": float(threshold)}
    if score is not None:
        body["score"] = float(score)
    if expected is not None:
        body["expected"] = expected
    if actual is not None:
        body["actual"] = actual
    return await _request("POST", f"/api/v1/deployments/{deployment_id}/drift", body)


# ------------------------------------------------------------------ evals & board
@server.tool()
async def list_eval_sets(project: str) -> dict:
    """LLM/model evaluation sets in a project."""
    found = await _project(project)
    return await _request("GET", f"/api/v1/projects/{found['id']}/llm/eval-sets")


@server.tool()
async def get_eval_slices(eval_run_id: str, slice_key: str = "slice") -> dict:
    """Slice-level breakdown (mean score & pass rate) for an eval run."""
    return await _request(
        "GET", f"/api/v1/llm/eval-runs/{eval_run_id}/slices?slice_key={quote(slice_key)}")


@server.tool()
async def list_tasks(project: str) -> dict:
    """Project board tasks."""
    found = await _project(project)
    return await _request("GET", f"/api/v1/projects/{found['id']}/tasks")


@server.tool()
async def update_task(task_id: str, status: str = "", title: str = "") -> dict:
    """Update a project board task status or title."""
    body: dict[str, Any] = {}
    if status:
        body["status"] = status
    if title:
        body["title"] = title
    return await _request("PATCH", f"/api/v1/tasks/{task_id}", body)


# ------------------------------------------------------------------ resources & prompts
@server.resource("spice://projects")
async def resource_projects() -> str:
    """All projects visible to the caller."""
    return json.dumps(await list_projects(), indent=2)


@server.resource("spice://projects/{project}/summary")
async def resource_project_summary(project: str) -> str:
    """Project overview: runs, deployments and supervisor health."""
    found = await _project(project)
    runs = await list_runs(found["id"], limit=20)
    deps = await list_deployments(found["id"])
    return json.dumps({"project": found, "runs": runs["runs"],
                       "deployments": deps.get("deployments", [])}, indent=2)


@server.resource("spice://projects/{project}/runs/{run}")
async def resource_run(project: str, run: str) -> str:
    """Detailed run card including config, summary and metric keys."""
    return json.dumps(await get_run(project, run), indent=2)


@server.prompt()
def diagnose_run(project: str, run: str) -> str:
    """Diagnose a stalled, diverged, or failed training run."""
    return (
        f"Inspect run `{run}` in project `{project}`:\n"
        f"1. Call `get_run('{project}', '{run}')` to read config, summary and metric keys.\n"
        f"2. Call `get_metrics('{project}', '{run}', keys='loss,train/loss,sys/gpu0/util,sys/gpu0/mem_pct')`.\n"
        f"3. Call `tail_log('{project}', name='train', tag='{run}')` and `health('{project}')`.\n"
        f"4. Summarize root cause (NaN, divergence, GPU idle, OOM) and suggest `reproduce_run` or `start_job`."
    )


@server.prompt()
def experiment_review(project: str, runs: str) -> str:
    """Compare multiple runs and summarize model candidates."""
    return (
        f"Review experiments [{runs}] in project `{project}`:\n"
        f"1. Call `compare_runs('{project}', runs={runs.split(',')!r})`.\n"
        f"2. Call `list_artifacts('{project}', kind='model')` and `get_model_card` for top candidates.\n"
        f"3. Recommend which version to promote via `promote_artifact`."
    )


def mount_remote(fastapi_app):
    """Wrap `server.streamable_http_app()` so each request uses its Bearer token in-process."""
    inner = server.streamable_http_app()

    async def asgi_wrapper(scope, receive, send):
        if scope["type"] == "http":
            auth = ""
            for k, v in scope.get("headers") or []:
                if k.lower() == b"authorization":
                    auth = v.decode("latin-1")
                    break
            token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            # Starlette's app.mount("/mcp", ...) strips "/mcp" from scope["path"],
            # while streamable_http_app() expects "/mcp".
            sub_scope = {**scope, "path": "/mcp", "raw_path": b"/mcp"}
            t1 = _ctx_token.set(token)
            t2 = _ctx_app.set(fastapi_app)
            try:
                await inner(sub_scope, receive, send)
            finally:
                _ctx_app.reset(t2)
                _ctx_token.reset(t1)
        else:
            await inner(scope, receive, send)

    return asgi_wrapper


def main() -> None:
    if not TOKEN:
        raise SystemExit("SPICE_MONITOR_TOKEN is not set")
    server.run("stdio")


if __name__ == "__main__":
    main()
