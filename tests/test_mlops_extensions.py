# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import datetime as dt
import json
import subprocess

import pytest
from fastapi.testclient import TestClient

from spice_monitor.adapters import registry as adapter_registry
from spice_monitor.adapters.base import JobSpec
from spice_monitor.adapters.k8s import K8sAdapter
from spice_monitor.adapters.ssh_pool import SshPoolAdapter
from spice_monitor.auth import passwords
from spice_monitor.exec import health as health_exec
from spice_monitor.exec.flow.cron import CronScheduler, cron_matches
from spice_monitor.exec.graph import nodes as graph_nodes
from spice_monitor.server.app import create_app
from spice_monitor.store import evals as evals_store
from spice_monitor.store import orgs, projects, serving as serving_store, users
from spice_monitor.store.db import init_sync, connect


def _proc(rc=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], rc, stdout=stdout, stderr=stderr)


@pytest.fixture()
def client_and_project(tmp_path):
    db_path = str(tmp_path / "monitor.db")
    init_sync(db_path)

    import asyncio
    import time

    async def seed():
        async with connect(db_path) as conn:
            await users.create(
                conn, "u-admin", "admin@example.org", "Admin",
                passwords.hash_password("secret123"), time.time(), is_admin=1)
            await conn.commit()

    asyncio.run(seed())
    app = create_app(db_path, watch=False)
    with TestClient(app) as tc:
        assert tc.post("/api/v1/auth/login", json={
            "email": "admin@example.org", "password": "secret123"
        }).status_code == 200
        org = tc.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"})
        assert org.status_code == 201
        proj = tc.post("/api/v1/projects", json={
            "org_id": org.json()["id"], "slug": "exp", "name": "Experiments"
        })
        assert proj.status_code == 201
        tok = tc.post("/api/v1/auth/tokens", json={
            "name": "ci", "scopes": ["read", "write", "ingest", "exec"]
        })
        assert tok.status_code == 201
        token = tok.json()["token"]
        yield tc, proj.json()["id"], {"Authorization": f"Bearer {token}"}


def test_ssh_pool_adapter_probe_push_status():
    calls = []

    def fake_runner(argv, **kwargs):
        calls.append(argv)
        cmd = argv[-1]
        if "echo ok" in cmd:
            return _proc(0, "ok\n")
        if "nvidia-smi" in cmd:
            return _proc(0, "0, 5, 100, 16000\n1, 90, 12000, 16000\n")
        if "nohup" in cmd:
            return _proc(0, "4242\n")
        if "kill -0" in cmd:
            return _proc(0, "running\n")
        return _proc(0, "")

    adapter = SshPoolAdapter(hosts="gpu1,gpu2", command="python train.py",
                             gpus_per_job=1, runner=fake_runner)
    probed = adapter.probe()
    assert probed["ok"] is True
    assert probed["total_free_gpus"] == 2
    ext_id = adapter.push(JobSpec(run_key="r1"))
    assert ext_id.startswith("gpu1:4242:")
    assert adapter.status(ext_id) == "running"
    assert "ssh_pool" in {s["name"] for s in adapter_registry.schema()}


def test_k8s_adapter_manifest_and_status():
    def fake_runner(argv, **kwargs):
        if "namespace" in argv:
            return _proc(0, "namespace/default\n")
        if "apply" in argv:
            return _proc(0, "job.batch/spice-r1 created\n")
        if "get" in argv:
            return _proc(0, json.dumps({"status": {"succeeded": 1}}))
        return _proc(0, "")

    k8s = K8sAdapter(namespace="ml", image="pytorch:2.5",
                     command="python train.py", gpus=2, runner=fake_runner)
    assert k8s.probe()["ok"] is True
    ext_id = k8s.push(JobSpec(run_key="r1"))
    assert ext_id.startswith("ml/spice-r1-")
    assert k8s.status(ext_id) == "complete"
    assert "k8s" in {s["name"] for s in adapter_registry.schema()}


def test_health_telemetry_idle_and_oom():
    out = health_exec.analyze_telemetry(
        {}, [1.0, 2.0, 0.5, 1.5, 3.0], [99.0, 98.5, 99.1, 98.2, 99.4])
    assert "gpu_idle" in out
    assert "oom_risk" in out


def test_cron_matches():
    when = dt.datetime(2026, 12, 8, 14, 30, tzinfo=dt.timezone.utc)
    assert cron_matches("30 14 * * *", when) is True
    assert cron_matches("*/15 * * * *", when) is True
    assert cron_matches("0 12 * * *", when) is False


def test_cron_scheduler_tick_records_run(tmp_path):
    import asyncio
    import time

    from spice_monitor.store import flows as flows_store

    db_path = str(tmp_path / "cron.db")
    init_sync(db_path)

    async def scenario():
        async with connect(db_path) as conn:
            now = time.time()
            await orgs.create(conn, "org-1", "lab", "Lab", now)
            await projects.create(
                conn, "proj-1", "org-1", "exp", "Exp", "", "generic", {}, None, now)
            proj_id = "proj-1"
            # Non-cron flow should be skipped without error.
            await flows_store.create(conn, proj_id, "non-cron", {
                "nodes": [{"id": "t1", "type": "trigger", "data": {"event": "session.done"}}],
                "edges": [],
            })
            # Matching cron flow should execute and record a flow_run.
            await flows_store.create(conn, proj_id, "every-1430", {
                "trigger": "cron",
                "cron": "30 14 * * *",
                "nodes": [
                    {"id": "t1", "type": "trigger", "data": {"event": "manual"}},
                    {"id": "a1", "type": "action", "data": {"action": "continue"}},
                ],
                "edges": [{"id": "e1", "source": "t1", "target": "a1"}],
            })
            await conn.commit()

        sched = CronScheduler(db_path)
        when = dt.datetime(2026, 12, 8, 14, 30, tzinfo=dt.timezone.utc)
        ran = await sched.tick(when)
        assert ran == 1

        async with connect(db_path) as conn:
            runs = await flows_store.list_runs(conn, proj_id)
            assert len(runs) == 1
            assert runs[0]["trigger"] == "cron"
            assert runs[0]["status"] == "succeeded"

    asyncio.run(scenario())


def test_container_dag_node_catalog():
    types = {n["type"] for n in graph_nodes.catalog()}
    assert "container" in types


def test_serving_drift_datasets_compat_and_model_card(client_and_project):
    tc, pid, hdr = client_and_project

    # 1. Create run with provenance + group and test reproduce + group_runs
    r1 = tc.post(f"/api/v1/projects/{pid}/runs", headers=hdr, json={
        "key": "dist-r0",
        "config": {
            "group": "ddp-1", "rank": 0, "world_size": 2, "seed": 42,
            "provenance": {"command": "python train.py", "git_commit": "abc123"}
        }
    })
    assert r1.status_code == 201
    run_id = r1.json()["id"]

    got = tc.get(f"/api/v1/runs/{run_id}", headers=hdr)
    assert got.status_code == 200
    assert len(got.json()["group_runs"]) == 1

    repro = tc.post(f"/api/v1/runs/{run_id}/reproduce", headers=hdr, json={})
    assert repro.status_code == 200
    assert repro.json()["reproduce"]["command"] == "python train.py"
    assert repro.json()["reproduce"]["seed"] == 42

    # 2. Register artifact + generate model card
    art = tc.post(f"/api/v1/projects/{pid}/artifacts", headers=hdr, json={
        "name": "resnet", "kind": "model", "uri": "s3://bucket/resnet.pt",
        "run_id": run_id, "role": "output"
    })
    assert art.status_code == 201
    aid = art.json()["id"]
    mc = tc.get(f"/api/v1/artifacts/{aid}/model-card?format=md", headers=hdr)
    assert mc.status_code == 200
    assert "# Model Card: resnet v1" in mc.json()["markdown"]

    # 3. Deploy artifact + drift check
    dep = tc.post(f"/api/v1/projects/{pid}/deployments", headers=hdr, json={
        "artifact_id": aid, "name": "resnet-prod", "backend": "vllm"
    })
    assert dep.status_code == 201
    dep_id = dep.json()["id"]

    drift = tc.post(f"/api/v1/deployments/{dep_id}/drift", headers=hdr, json={
        "metric": "psi",
        "expected": [0.1, 0.12, 0.11, 0.13, 0.09],
        "actual": [5.0, 5.2, 5.1, 5.3, 4.9],
        "threshold": 0.2,
    })
    assert drift.status_code == 201
    assert drift.json()["status"] == "drifted"

    # 4. External dataset + stats
    ds = tc.post(f"/api/v1/projects/{pid}/datasets", headers=hdr,
                 json={"name": "imagenet-1m"})
    assert ds.status_code == 201
    did = ds.json()["id"]
    dv = tc.post(f"/api/v1/projects/{pid}/datasets/{did}/versions", headers=hdr, json={
        "external_uri": "s3://bucket/imagenet/",
        "total_files": 1281167,
        "total_bytes": 150000000000,
        "stats": {"classes": 1000},
    })
    assert dv.status_code == 201
    assert dv.json()["version"]["n_files"] == 1281167
    assert dv.json()["version"]["stats"]["classes"] == 1000

    # 5. MLflow compat + OTLP /v1/traces
    ml_run = tc.post("/api/2.0/mlflow/runs/create", headers=hdr, json={
        "experiment_id": pid, "run_name": "yolo-v8"
    })
    assert ml_run.status_code == 200
    ml_id = ml_run.json()["run"]["info"]["run_id"]
    assert tc.post("/api/2.0/mlflow/runs/log-metric", headers=hdr, json={
        "run_id": ml_id, "key": "map50", "value": 0.85, "step": 10
    }).status_code == 200
    assert tc.post("/api/2.0/mlflow/runs/update", headers=hdr, json={
        "run_id": ml_id, "status": "FINISHED"
    }).status_code == 200

    otlp = tc.post(f"/v1/traces?project_id={pid}", headers=hdr, json={
        "resourceSpans": [{
            "scopeSpans": [{
                "spans": [{
                    "traceId": "t1", "spanId": "s1", "name": "chat",
                    "attributes": [
                        {"key": "gen_ai.request.model", "value": {"stringValue": "gpt-4o"}},
                        {"key": "gen_ai.usage.input_tokens", "value": {"intValue": 120}},
                    ]
                }]
            }]
        }]
    })
    assert otlp.status_code == 200
    assert otlp.json()["ingested"] == 1

    # 6. Eval slice breakdown pure helper
    slices = evals_store.slice_breakdown(
        {"results": [
            {"item_id": "i1", "score": 1.0, "passed": True},
            {"item_id": "i2", "score": 0.0, "passed": False},
        ]},
        {"i1": {"metadata": {"slice": "math"}},
         "i2": {"metadata": {"slice": "code"}}},
    )
    assert slices["math"]["pass_rate"] == 1.0
    assert slices["code"]["pass_rate"] == 0.0

    # 7. Batch GET endpoint
    batch = tc.post("/api/v1/batch", headers=hdr, json={
        "requests": [
            {"id": "p", "method": "GET", "path": "/api/v1/projects"},
            {"id": "r", "method": "GET", "path": f"/api/v1/runs/{run_id}"},
            {"id": "bad", "method": "POST", "path": "/api/v1/projects"},
            {"id": "ext", "method": "GET", "path": "/api/2.0/mlflow/runs/create"},
        ]
    })
    assert batch.status_code == 200
    by_id = {r["id"]: r for r in batch.json()["responses"]}
    assert by_id["p"]["status"] == 200
    assert len(by_id["p"]["body"]["projects"]) == 1
    assert by_id["r"]["status"] == 200
    assert by_id["r"]["body"]["run"]["id"] == run_id
    assert by_id["bad"]["status"] == 405
    assert by_id["ext"]["status"] == 400
