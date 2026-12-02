# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from sqlalchemy import func, select

from spice_monitor.auth.passwords import hash_password
from spice_monitor.server.app import create_app
from spice_monitor.sources import mlflow_import
from spice_monitor.store import runs as runs_store
from spice_monitor.store.db import connect, init_sync
from spice_monitor.store.models import Metric, Org, Project, User

from sync_store import add, count

PASSWORD = "correct horse battery"


def _dump(tmp_path):
    payload = {"runs": [
        {"info": {"run_id": "abc123def", "run_name": "first",
                  "status": "FINISHED"},
         "data": {
             "params": {"lr": "0.001", "batch": "32", "use_x": "true"},
             "tags": [{"key": "team", "value": "lab"}],
             "metrics": {
                 "loss": [{"step": 1, "value": 1.0,
                           "timestamp": 1700000000000},
                          {"step": 2, "value": 0.5}],
                 "acc": {"1": 0.5, "2": 0.8},
                 "lr": 0.001}}},
        {"info": {"run_id": "def456", "run_name": "first", "status": "FAILED"},
         "data": {"metrics": {"loss": 0.9}}},
    ]}
    path = tmp_path / "runs.json"
    path.write_text(json.dumps(payload))
    return str(path)


def _db(tmp_path):
    path = str(tmp_path / "m.db")
    init_sync(path)
    now = time.time()
    add(path, Org, id="o", slug="lab", name="Lab", created_at=now)
    add(path, Project, id="p", org_id="o", slug="exp", name="Exp",
        created_at=now)
    return path


async def test_a_rest_dump_becomes_runs_and_series(tmp_path):
    path = _db(tmp_path)
    async with connect(path) as conn:
        out = await mlflow_import.import_path(conn, "p", _dump(tmp_path))
        assert out["runs"] == 2
        assert out["points"] == 6
        first = await runs_store.by_key(conn, "p", "first")
        assert first["state"] == "complete"
        assert first["config"]["lr"] == 0.001
        assert first["config"]["batch"] == 32
        assert first["config"]["use_x"] is True
        assert first["config"]["mlflow"]["run_id"] == "abc123def"
        loss = await conn.execute(
            select(Metric.step, Metric.value)
            .where(Metric.run_id == first["id"], Metric.key == "loss")
            .order_by(Metric.step))
        assert [(row.step, row.value) for row in loss] == [(1.0, 1.0), (2.0, 0.5)]
        acc = (await conn.execute(
            select(func.count()).select_from(Metric)
            .where(Metric.run_id == first["id"], Metric.key == "acc"))).scalar()
        assert acc == 2
        second = await runs_store.by_key(conn, "p", "first-def456")
        assert second["state"] == "error"
        assert second["id"] != first["id"]


async def test_importing_the_same_source_twice_adds_nothing(tmp_path):
    path = _db(tmp_path)
    source = _dump(tmp_path)
    async with connect(path) as conn:
        await mlflow_import.import_path(conn, "p", source)
        again = await mlflow_import.import_path(conn, "p", source)
        assert again["points"] == 0
        assert again["skipped"] == 6
    assert count(path, Metric) == 6


async def test_a_file_store_directory_is_readable(tmp_path):
    root = tmp_path / "mlruns" / "0" / "run-7"
    (root / "params").mkdir(parents=True)
    (root / "metrics").mkdir()
    (root / "tags").mkdir()
    (root / "meta.yaml").write_text(
        "run_id: run-7\nstatus: FINISHED\nstart_time: 1700000000000\n")
    (root / "params" / "lr").write_text("0.01")
    (root / "tags" / "mlflow.runName").write_text("store-run")
    (root / "metrics" / "loss").write_text(
        "1700000000000 2.0 0\n1700000001000 1.2 1\n")
    path = _db(tmp_path)
    async with connect(path) as conn:
        out = await mlflow_import.import_path(conn, "p", str(tmp_path / "mlruns"))
        assert out["runs"] == 1 and out["points"] == 2
        run = await runs_store.by_key(conn, "p", "store-run")
        assert run["config"]["lr"] == 0.01
        assert run["config"]["mlflow"]["run_id"] == "run-7"


def test_an_empty_directory_is_a_not_found(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(FileNotFoundError):
        mlflow_import.read_source(str(empty))


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "a.db")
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


def test_the_api_imports_and_refuses_unknown_paths(client, tmp_path):
    c, project = client
    path = _dump(tmp_path)
    made = c.post(f"/api/v1/projects/{project['id']}/import/mlflow",
                  json={"path": path, "prefix": "m-"})
    assert made.status_code == 201, made.text
    assert made.json()["runs"] == 2
    listed = c.get(f"/api/v1/projects/{project['id']}/runs").json()["runs"]
    assert {run["key"] for run in listed} == {"m-first", "m-first-def456"}
    assert c.post(f"/api/v1/projects/{project['id']}/import/mlflow",
                  json={"path": str(tmp_path / "nope.json")}).status_code == 404