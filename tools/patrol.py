#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""One read-only health check of a training project through the monitor API.

The monitor owns the queue now, so a patrol reads the monitor's own state
instead of a supervisor log: the project's runs, its latest exec job, and the
session that job is waiting on.

    SPICE_MONITOR_URL=http://monitor.example.org:8080 \
    SPICE_MONITOR_TOKEN=spice_... \
    python tools/patrol.py --project posttrain

Exit status 0 means every check passed, 1 means at least one needs a human and
2 means the monitor itself could not be read. `--ssh root@host` adds memory,
disk, monitor-service and stray-supervisor checks on the training box; when
SSH is unavailable the host section is reported as skipped and does not fail
the run.

A job that ended `failed`, `stopped` or `canceled` needs a person; the refill
scheduler leaves those alone on purpose. A session that has outlived its time
budget needs one too.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

SESSION_OVER_BUDGET = 11.5 * 3600  # a session budgets 10.5 h of work
MEM_FLOOR_MB = 80
DISK_FLOOR_MB = 1024
NEEDS_A_PERSON = ("failed", "stopped", "canceled")


class PatrolError(RuntimeError):
    pass


def get(url: str, token: str, path: str):
    request = urllib.request.Request(
        url.rstrip("/") + path, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        raise PatrolError(f"GET {path} -> {exc.code} {exc.reason}") from exc
    except OSError as exc:
        raise PatrolError(f"GET {path} -> {exc}") from exc
    text = body.decode("utf-8", "replace")
    try:
        return json.loads(text)
    except ValueError as exc:
        raise PatrolError(f"GET {path} -> not JSON") from exc


def summarize_runs(payload: dict) -> dict:
    runs = payload["runs"]
    done = running = queued = 0
    current = None
    for run in runs:
        summary = run.get("summary") or {}
        if isinstance(summary, str):
            try:
                summary = json.loads(summary)
            except ValueError:
                summary = {}
        state = run.get("state") or ""
        if state in ("done", "complete", "finished"):
            done += 1
        elif state == "running":
            running += 1
            current = (run.get("key"), summary)
        elif state in ("queued", "partial"):
            queued += 1
    return {"total": len(runs), "done": done, "running": running,
            "queued": queued, "current": current}


def latest_session(sessions: list[dict]) -> dict | None:
    if not sessions:
        return None
    return max(sessions, key=lambda item: item.get("started_at") or 0)


def host_check(host: str) -> dict:
    command = ("free -m | awk '/^Mem:/{print $7}'; "
               "df -m / | awk 'NR==2{print $4}'; "
               "systemctl is-active spice-monitor; "
               # The bracket keeps pgrep from matching this very command,
               # whose text contains the pattern.
               "pgrep -fc '[s]upervisor\\.py' || true")
    try:
        out = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", host,
             command],
            capture_output=True, text=True, timeout=25)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"error": str(exc)}
    if out.returncode != 0:
        return {"error": out.stderr.strip() or f"ssh exit {out.returncode}"}
    lines = out.stdout.split()
    try:
        return {"mem_free_mb": int(lines[0]), "disk_free_mb": int(lines[1]),
                "monitor": lines[2], "supervisors": int(lines[3])}
    except (IndexError, ValueError):
        return {"error": f"unexpected ssh output: {out.stdout!r}"}


def check_job(job: dict, detail: dict | None, now: float,
              notes: list[str], problems: list[str]) -> dict:
    state = job.get("state") or ""
    spec = job.get("spec") or {}
    out = {"state": state, "current": "", "session": None}
    if state in NEEDS_A_PERSON:
        problems.append(f"last exec job {state}: {job.get('error') or 'no error recorded'}")
        return out
    if state not in ("queued", "running"):
        notes.append(f"last exec job is {state or '?'}")
        return out
    queue = [str(tag) for tag in spec.get("queue") or []]
    out["current"] = spec.get("current") or (queue[0] if queue else "")
    out["queue"] = len(queue)
    session = latest_session((detail or {}).get("sessions") or [])
    if session:
        out["session"] = session
        age = now - float(session.get("started_at") or now)
        if session.get("state") == "running" and age > SESSION_OVER_BUDGET:
            problems.append(
                f"session of {out['current'] or '?'} has run {age / 3600:.1f} h "
                f"without a harvest (budget {SESSION_OVER_BUDGET // 3600:.1f} h)")
    return out


def patrol(args) -> int:
    now = time.time()
    notes: list[str] = []
    problems: list[str] = []

    try:
        health = get(args.url, args.token, "/api/v1/health")
        projects = get(args.url, args.token, "/api/v1/projects")["projects"]
    except PatrolError as exc:
        print(f"MONITOR UNREACHABLE: {exc}")
        return 2
    project = next((item for item in projects
                    if args.project in (item["slug"], item["id"])), None)
    if project is None:
        print(f"MONITOR ERROR: no project {args.project!r}")
        return 2

    try:
        runs = get(args.url, args.token,
                   f"/api/v1/projects/{project['id']}/runs")
        jobs = get(args.url, args.token,
                   f"/api/v1/projects/{project['id']}/exec/jobs")["jobs"]
    except PatrolError as exc:
        print(f"MONITOR UNREACHABLE: {exc}")
        return 2
    summary = summarize_runs(runs)
    job = jobs[0] if jobs else None
    detail = None
    if job and job.get("state") in ("queued", "running"):
        try:
            detail = get(args.url, args.token,
                         f"/api/v1/exec/jobs/{job['id']}")
        except PatrolError as exc:
            notes.append(f"job detail unavailable: {exc}")
    found = check_job(job or {}, detail, now, notes, problems) if job else {}

    host = host_check(args.ssh) if args.ssh else None
    if host and "error" in host:
        notes.append(f"host check skipped: {host['error']}")
    elif host:
        if host["mem_free_mb"] < MEM_FLOOR_MB:
            problems.append(
                f"only {host['mem_free_mb']} MB RAM left on the training box")
        if host["disk_free_mb"] < DISK_FLOOR_MB:
            problems.append(
                f"only {host['disk_free_mb']} MB disk left on the training box")
        if host["monitor"] != "active":
            problems.append("spice-monitor.service is not active")
        if host["supervisors"] >= 1:
            # Two engines on one queue would push two kernels beside each
            # other; the monitor is the only one that may run now.
            problems.append(
                "a supervisor.py process is running beside the monitor")

    print(f"MONITOR {health.get('service', '?')} @ {args.url}")
    print(f"PROJECT {project['name']} ({project['slug']}): "
          f"{summary['done']} done, {summary['running']} running, "
          f"{summary['queued']} queued of {summary['total']}")
    if job:
        line = f"JOB {job['id'][:8]} {found.get('state') or job.get('state')}"
        if found.get("current"):
            line += f", current {found['current']}"
        if found.get("queue"):
            line += f", {found['queue']} in queue"
        print(line)
        session = found.get("session")
        if session:
            age = (now - float(session.get("started_at") or now)) / 3600
            print(f"SESSION {session.get('state') or '?'}, {age:.1f} h elapsed")
    else:
        print("JOB none yet")
    if host and "error" not in host:
        print(f"HOST {args.ssh}: {host['mem_free_mb']} MB RAM free, "
              f"{host['disk_free_mb']} MB disk free, "
              f"monitor {host['monitor']}, "
              f"stray supervisors {host['supervisors']}")
    for note in notes:
        print(f"NOTE {note}")
    if problems:
        for problem in problems:
            print(f"ALERT {problem}")
        return 1
    print("OK all checks passed")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get(
        "SPICE_MONITOR_URL", "http://127.0.0.1:8080"))
    parser.add_argument("--token", default=os.environ.get(
        "SPICE_MONITOR_TOKEN", ""))
    parser.add_argument("--project", default=os.environ.get(
        "SPICE_MONITOR_PROJECT", "posttrain"))
    parser.add_argument("--ssh", default=os.environ.get("SPICE_PATROL_SSH", ""),
                        help="training box, e.g. root@training.example.org; empty skips")
    args = parser.parse_args()
    if not args.token:
        print("SPICE_MONITOR_TOKEN is not set", file=sys.stderr)
        return 2
    return patrol(args)


if __name__ == "__main__":
    raise SystemExit(main())
