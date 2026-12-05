# SPDX-License-Identifier: AGPL-3.0-or-later

import json

from spice_monitor.client import spice_track


class _Response:
    def __init__(self, status=201, body=b"{}"):
        self.status = status
        self._body = body
        self.headers = {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None


def test_mime_for_keeps_molecules_and_meshes_apart():
    # The 3D panel routes on these types: chemical/* goes to Mol*,
    # model/* and application/ply go to the mesh viewer.
    assert spice_track.mime_for("design.pdb") == "chemical/x-pdb"
    assert spice_track.mime_for("state.CIF") == "chemical/x-cif"
    assert spice_track.mime_for("mesh.glb") == "model/gltf-binary"
    assert spice_track.mime_for("scene.gltf") == "model/gltf+json"
    assert spice_track.mime_for("part.obj") == "model/obj"
    assert spice_track.mime_for("part.stl") == "model/stl"
    assert spice_track.mime_for("cloud.ply") == "application/ply"


def test_mime_for_falls_back_to_the_os_table():
    assert spice_track.mime_for("figure.png") == "image/png"
    assert spice_track.mime_for("notes.unknownext").endswith("octet-stream")


def _capture(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout=0):
        calls.append(request)
        return _Response()

    monkeypatch.setattr(spice_track.urllib.request, "urlopen", fake_urlopen)
    return calls


def test_the_single_file_client_registers_logs_and_finishes(tmp_path,
                                                            monkeypatch):
    calls = _capture(monkeypatch)
    run = spice_track.init(server="http://m", token="t", project="p",
                           run="r", config={"lr": 1e-3},
                           capture_provenance=False,
                           spool_dir=str(tmp_path), flush_seconds=60.0)
    run.log(1, loss=0.5)
    assert run.sync()
    run.finish("finished")

    paths = [request.full_url for request in calls]
    assert paths[0].endswith("/api/v1/projects/p/runs")
    assert json.loads(calls[0].data)["config"] == {"lr": 1e-3}
    metrics = [request for request in calls
               if request.full_url.endswith("/ingest/metrics")][0]
    point = json.loads(metrics.data)["points"][0]
    assert point["key"] == "loss"
    assert point["value"] == 0.5
    assert point["id"]
    heartbeat = [request for request in calls
                 if request.full_url.endswith("/ingest/heartbeat")][-1]
    assert json.loads(heartbeat.data)["state"] == "finished"


def test_the_single_file_client_uploads_files_as_multipart(tmp_path,
                                                           monkeypatch):
    calls = _capture(monkeypatch)
    run = spice_track.init(server="http://m", token="t", project="p",
                           run="r", capture_provenance=False,
                           spool_dir=str(tmp_path), flush_seconds=60.0)
    local = tmp_path / "events.log"
    local.write_bytes(b"abc")
    assert run.upload_files({"runs/a/events.log": str(local)})

    request = calls[-1]
    assert request.full_url.endswith("/api/v1/projects/p/files/upload")
    content_type = request.get_header("Content-type")
    assert content_type.startswith("multipart/form-data; boundary=")
    assert b'name="paths"' in request.data
    assert b"runs/a/events.log" in request.data
    assert b'name="files"; filename="events.log"' in request.data
    assert b"abc" in request.data
    run.finish()


def test_the_single_file_client_waits_longer_for_a_checkpoint(tmp_path,
                                                              monkeypatch):
    timeouts = []

    def fake_urlopen(request, timeout=0):
        timeouts.append(timeout)
        return _Response()

    monkeypatch.setattr(spice_track.urllib.request, "urlopen", fake_urlopen)
    run = spice_track.init(server="http://m", token="t", project="p",
                           run="r", capture_provenance=False,
                           spool_dir=str(tmp_path), flush_seconds=60.0)
    path = tmp_path / "ckpt.bin"
    path.write_bytes(b"x" * (2 << 20))
    assert run.log_artifact("ckpt", str(path), kind="model")
    assert timeouts[-1] == 60.0
    run.finish()


def test_the_single_file_client_captures_provenance_by_default(tmp_path,
                                                               monkeypatch):
    _capture(monkeypatch)
    run = spice_track.init(server="http://m", token="t", project="p",
                           run="r", spool_dir=str(tmp_path),
                           flush_seconds=60.0)
    provenance = run.settings.config["provenance"]
    assert provenance["host"]
    assert provenance["python"]
    run.finish()