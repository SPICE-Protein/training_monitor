# SPDX-License-Identifier: AGPL-3.0-or-later

import os
import struct
import time

import pytest
from fastapi.testclient import TestClient

from spice_monitor.auth.passwords import hash_password
from spice_monitor.server.app import create_app
from spice_monitor.sources import tensorboard_import
from spice_monitor.store.db import connect, init_sync
from spice_monitor.store.models import Metric, Org, Project, User

from sync_store import add, count

PASSWORD = "correct horse battery"


def _varint(n: int) -> bytes:
    out = b""
    while True:
        byte = n & 0x7F
        n >>= 7
        out += bytes([byte | (0x80 if n else 0)])
        if not n:
            return out


def _key(field: int, wire: int) -> bytes:
    return _varint(field << 3 | wire)


def _ld(field: int, data: bytes) -> bytes:
    return _key(field, 2) + _varint(len(data)) + data


def _f32(field: int, value: float) -> bytes:
    return _key(field, 5) + struct.pack("<f", value)


def _f64(field: int, value: float) -> bytes:
    return _key(field, 1) + struct.pack("<d", value)


def _vi(field: int, value: int) -> bytes:
    return _key(field, 0) + _varint(value)


def _event(step: int, tag: str, value: float, tensor: bool = False) -> bytes:
    if tensor:
        # tf2 writes the scalar inside a TensorProto.
        payload = _vi(1, 1) + _ld(4, struct.pack("<f", value))
        val = _ld(1, tag.encode()) + _ld(8, payload)
    else:
        val = _ld(1, tag.encode()) + _f32(2, value)
    return _f64(1, 100.0 + step) + _vi(2, step) + _ld(5, _ld(1, val))


def _record(payload: bytes) -> bytes:
    return struct.pack("<Q", len(payload)) + b"\0" * 4 + payload + b"\0" * 4


def _write_events(path: str, events: list[bytes]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        for event in events:
            f.write(_record(event))


def test_scalars_reads_both_tf1_and_tf2_values(tmp_path):
    path = str(tmp_path / "events.out.tfevents.1")
    _write_events(path, [
        _event(1, "loss", 0.9),
        _event(2, "loss", 0.5),
        _event(2, "acc", 0.75, tensor=True),
    ])
    got = list(tensorboard_import.scalars(path))
    assert [(tag, step) for tag, step, _, _ in got] == [
        ("loss", 1), ("loss", 2), ("acc", 2)]
    assert round(got[1][3], 5) == 0.5
    assert round(got[2][3], 5) == 0.75


def test_a_file_written_in_two_appends_reads_both_records(tmp_path):
    path = str(tmp_path / "events.out.tfevents.2")
    _write_events(path, [_event(1, "loss", 0.9)])
    with open(path, "ab") as f:
        f.write(_record(_event(2, "loss", 0.4)))
    assert [step for _, step, _, _ in tensorboard_import.scalars(path)] == [1, 2]


def test_a_truncated_file_stops_without_raising(tmp_path):
    path = str(tmp_path / "events.out.tfevents.3")
    _write_events(path, [_event(1, "loss", 0.9)])
    with open(path, "ab") as f:
        f.write(b"\x10\x00\x00")  # a partial header
    assert len(list(tensorboard_import.scalars(path))) == 1


async def test_import_skips_points_it_already_has(tmp_path):
    db = str(tmp_path / "m.db")
    init_sync(db)
    add(db, Org, id="o", slug="lab", name="Lab", created_at=time.time())
    add(db, Project, id="p", org_id="o", slug="posttrain", name="Posttrain",
        created_at=time.time())
    path = str(tmp_path / "run" / "events.out.tfevents.4")
    _write_events(path, [_event(1, "loss", 0.9), _event(2, "loss", 0.5)])

    async with connect(db) as conn:
        first = await tensorboard_import.import_path(
            conn, "p", "1hyq", str(tmp_path / "run"))
        assert first["points"] == 2 and first["skipped"] == 0
        assert first["tags"] == {"loss": 2}

        second = await tensorboard_import.import_path(
            conn, "p", "1hyq", str(tmp_path / "run"))
        assert second["points"] == 0 and second["skipped"] == 2
    assert count(db, Metric) == 2


@pytest.fixture()
def client(tmp_path):
    db = str(tmp_path / "m.db")
    init_sync(db)
    add(db, User, id="u1", email="a@b", name="a",
        password_hash=hash_password(PASSWORD), is_admin=0,
        created_at=time.time())
    app = create_app(db, frontend_dir=str(tmp_path / "nofront"), watch=False)
    with TestClient(app) as c:
        c.post("/api/v1/auth/login", json={"email": "a@b", "password": PASSWORD})
        org = c.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"}).json()
        pid = c.post("/api/v1/projects", json={
            "org_id": org["id"], "slug": "posttrain", "name": "Posttrain"}).json()["id"]
        yield c, pid


def test_the_api_imports_a_run_and_the_series_shows_it(client, tmp_path):
    c, pid = client
    path = str(tmp_path / "tb" / "events.out.tfevents.5")
    _write_events(path, [_event(1, "loss", 0.9), _event(2, "loss", 0.5)])
    r = c.post(f"/api/v1/projects/{pid}/import/tensorboard",
               json={"run": "1hyq", "path": str(tmp_path / "tb")})
    assert r.status_code == 201, r.text
    assert r.json()["points"] == 2

    run = c.get(f"/api/v1/projects/{pid}/runs").json()["runs"][0]
    series = c.get(f"/api/v1/runs/{run['id']}/metrics?keys=loss").json()["series"]["loss"]
    assert series == [[1, pytest.approx(0.9, rel=1e-6)],
                      [2, pytest.approx(0.5, rel=1e-6)]]


def test_a_missing_path_is_404(client):
    c, pid = client
    r = c.post(f"/api/v1/projects/{pid}/import/tensorboard",
               json={"run": "1hyq", "path": "/nowhere/events"})
    assert r.status_code == 404