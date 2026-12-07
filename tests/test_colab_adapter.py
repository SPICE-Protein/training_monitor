# SPDX-License-Identifier: AGPL-3.0-or-later

"""The Colab adapter: grabbing, upload, status, logs, output and cancel."""

import json
import os
import sys
import types

import pytest

from spice_monitor.adapters import registry
from spice_monitor.adapters.base import AdapterError, JobSpec
from spice_monitor.adapters.colab import (
    ColabAdapter, _Kernel, _Session, pack_folder)
from spice_monitor.compute import colab as api

RUNTIME = {
    "name": "runtimes/abc",
    "runtimeSpec": {"variant": "VARIANT_GPU", "accelerator": "T4",
                    "shape": "SHAPE_STANDARD"},
    "connectionInfo": {
        "url": "https://runtime.example/",
        "token": "proxy-token",
        "expireTime": "2099-01-01T00:00:00Z",
    },
}


def _adapter(**kwargs) -> ColabAdapter:
    adapter = ColabAdapter(credentials="/creds.json",
                           command="python train.py", **kwargs)
    adapter._contents = lambda *args, **kwargs: {}
    adapter._http = lambda *args, **kwargs: {}
    return adapter


# ------------------------------------------------------------- spec choice
def test_auto_skips_cpu_and_tpu_and_prefers_the_bigger_gpu():
    specs = [
        {"variant": "VARIANT_CPU", "accelerator": "NONE",
         "shape": "SHAPE_STANDARD"},
        {"variant": "VARIANT_TPU", "accelerator": "V5E1",
         "shape": "SHAPE_HIGHMEM"},
        {"variant": "VARIANT_GPU", "accelerator": "T4",
         "shape": "SHAPE_STANDARD"},
        {"variant": "VARIANT_GPU", "accelerator": "L4",
         "shape": "SHAPE_HIGHMEM"},
    ]
    chosen = api._choose_specs(specs, "auto")
    assert [item["accelerator"] for item in chosen] == ["L4", "T4"]


def test_an_accelerator_and_shape_filter_the_eligible_specs():
    specs = [
        {"variant": "VARIANT_GPU", "accelerator": "T4",
         "shape": "SHAPE_STANDARD"},
        {"variant": "VARIANT_GPU", "accelerator": "T4",
         "shape": "SHAPE_HIGHMEM"},
    ]
    chosen = api._choose_specs(specs, "T4", "highmem")
    assert len(chosen) == 1 and chosen[0]["shape"] == "SHAPE_HIGHMEM"
    assert api._choose_specs(specs, "A100") == []


# ------------------------------------------------------------------- grab
def test_grab_tries_every_spec_and_retries_after_capacity(monkeypatch):
    specs = [
        {"variant": "VARIANT_GPU", "accelerator": "L4",
         "shape": "SHAPE_HIGHMEM"},
        {"variant": "VARIANT_GPU", "accelerator": "T4",
         "shape": "SHAPE_STANDARD"},
    ]
    monkeypatch.setattr(api, "eligible_specs", lambda creds: specs)
    monkeypatch.setattr(api, "list_runtimes", lambda creds: [])
    calls = []

    def create(creds, spec, runtime_id=""):
        calls.append(spec["accelerator"])
        return f"operations/{spec['accelerator']}", {}

    def wait(creds, name, timeout=300, interval=3):
        if name.endswith("L4"):
            raise api.CapacityError("no capacity")
        return RUNTIME

    monkeypatch.setattr(api, "create_runtime", create)
    monkeypatch.setattr(api, "wait_operation", wait)
    assert api.grab({}, "auto", timeout=5)["name"] == "runtimes/abc"
    assert calls == ["L4", "T4"]


def test_grab_refuses_an_accelerator_the_account_cannot_use(monkeypatch):
    monkeypatch.setattr(api, "eligible_specs", lambda creds: [
        {"variant": "VARIANT_GPU", "accelerator": "T4",
         "shape": "SHAPE_STANDARD"}])
    with pytest.raises(ValueError, match="not available"):
        api.grab({}, "A100", timeout=0)


def test_grab_gives_up_after_its_timeout(monkeypatch):
    specs = [{"variant": "VARIANT_GPU", "accelerator": "T4",
              "shape": "SHAPE_STANDARD"}]
    monkeypatch.setattr(api, "eligible_specs", lambda creds: specs)
    monkeypatch.setattr(api, "list_runtimes", lambda creds: [])
    monkeypatch.setattr(api, "create_runtime",
                        lambda creds, spec, runtime_id="":
                        ("operations/fail", {}))

    def no_capacity(*args, **kwargs):
        raise api.CapacityError("no capacity")

    monkeypatch.setattr(api, "wait_operation", no_capacity)
    with pytest.raises(api.CapacityError, match="grab timeout"):
        api.grab({}, "auto", timeout=0)


# ------------------------------------------------------------------ upload
def test_the_upload_skips_git_and_caches(tmp_path):
    (tmp_path / "train.py").write_text("print(1)")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("x")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "x.pyc").write_bytes(b"x")
    import io
    import tarfile
    body = pack_folder(str(tmp_path))
    with tarfile.open(fileobj=io.BytesIO(body)) as archive:
        names = set(archive.getnames())
    assert names == {"train.py"}


def test_an_oversized_upload_is_refused(tmp_path):
    (tmp_path / "big.bin").write_bytes(os.urandom(2048))
    adapter = _adapter(upload_dir=str(tmp_path), max_upload_mb=0.001)
    with pytest.raises(AdapterError, match="over the"):
        adapter._pack(str(tmp_path))


# -------------------------------------------------------------------- push
class _FakeKernel:
    def __init__(self):
        self.cells = []

    def execute(self, code, timeout=120):
        self.cells.append(code)
        return "SPICE_PID 7"

    def close(self):
        pass


def _install_push_fakes(adapter, monkeypatch, runtime=RUNTIME):
    kernel = _FakeKernel()
    uploads = []

    def contents(session, method, path, body=None, params=None, timeout=300):
        if method == "PUT":
            uploads.append((path, body))
        return {}

    def http(session, method, path, body=None, params=None, timeout=300):
        assert path == "kernels"
        return {"id": "kernel-1"}

    monkeypatch.setattr(api, "grab",
                        lambda creds, accelerator, shape, timeout, log:
                        runtime)
    monkeypatch.setattr(api, "load_credentials",
                        lambda path: {"refresh_token": "r",
                                      "quota_project": "p"})
    monkeypatch.setattr(api, "save_credentials", lambda path, creds: None)
    adapter._contents = contents
    adapter._http = http
    adapter._kernel = lambda session: kernel
    return kernel, uploads


def test_push_grabs_uploads_and_starts_the_command(tmp_path, monkeypatch):
    (tmp_path / "train.py").write_text("print(1)")
    adapter = _adapter(upload_dir=str(tmp_path))
    kernel, uploads = _install_push_fakes(adapter, monkeypatch)
    spec = JobSpec(run_key="P1", max_steps=12,
                   env={"FOO": "bar"})
    external = adapter.push(spec)
    assert external.startswith("runtimes/abc|kernel-1|_spice/P1-")
    assert any(path.endswith("upload.tar.gz") for path, _ in uploads)
    assert len(kernel.cells) == 1
    assert "python train.py" in kernel.cells[0]
    assert "'FOO': 'bar'" in kernel.cells[0]
    assert "SPICE_MAX_STEPS" in kernel.cells[0]


def test_a_failed_start_deletes_the_runtime(tmp_path, monkeypatch):
    (tmp_path / "train.py").write_text("print(1)")
    adapter = _adapter(upload_dir=str(tmp_path))
    deleted = []
    kernel, _ = _install_push_fakes(adapter, monkeypatch)
    monkeypatch.setattr(api, "delete_runtime",
                        lambda creds, name: deleted.append(name))
    kernel.execute = lambda code, timeout=120: (_ for _ in ()).throw(
        AdapterError("kernel died"))
    with pytest.raises(AdapterError, match="kernel died"):
        adapter.push(JobSpec(run_key="P1"))
    assert deleted == ["runtimes/abc"]


def test_an_upload_the_runtime_rejects_is_an_adapter_error(tmp_path,
                                                           monkeypatch):
    (tmp_path / "train.py").write_text("print(1)")
    adapter = _adapter(upload_dir=str(tmp_path))
    deleted = []
    _install_push_fakes(adapter, monkeypatch)
    monkeypatch.setattr(api, "delete_runtime",
                        lambda creds, name: deleted.append(name))

    def missing(*args, **kwargs):
        raise FileNotFoundError("contents")

    adapter._contents = missing
    with pytest.raises(AdapterError, match="did not accept the upload"):
        adapter.push(JobSpec(run_key="P1"))
    assert deleted == ["runtimes/abc"]


# ---------------------------------------------------------------- status
def _session(adapter, kernel, terminal=False, canceled=False):
    session = _Session(runtime_name="runtimes/abc", kernel_id="kernel-1",
                       root="_spice/P1-abcd", external="x",
                       runtime=RUNTIME, kernel=kernel, terminal=terminal,
                       canceled=canceled)
    adapter._sessions["x"] = session
    return session


def test_status_reads_the_status_file():
    adapter = _adapter()
    kernel = _FakeKernel()
    kernel.execute = lambda code, timeout=120: '{"state": "running"}'
    _session(adapter, kernel)
    assert adapter.status("x") == "running"

    kernel.execute = lambda code, timeout=120: '{"state": "done", "code": 0}'
    assert adapter.status("x") == "complete"


def test_status_reconnects_once_before_reporting_an_error(monkeypatch):
    adapter = _adapter()
    kernel = _FakeKernel()
    kernel.execute = lambda code, timeout=120: (_ for _ in ()).throw(
        AdapterError("lost"))
    session = _session(adapter, kernel)
    seen = []
    monkeypatch.setattr(adapter, "_reconnect",
                        lambda s: seen.append(s.external))
    assert adapter.status("x") == "error"
    assert seen == ["x"]


def test_status_reports_a_killed_process_as_an_error():
    adapter = _adapter()
    kernel = _FakeKernel()
    kernel.execute = lambda code, timeout=120: (
        '{"state": "error", "code": 137, "pid": 7}')
    _session(adapter, kernel)
    assert adapter.status("x") == "error"


def test_the_status_cell_checks_the_process_through_proc():
    adapter = _adapter()
    cell = adapter._status_cell(_session(adapter, _FakeKernel()))
    assert "/proc/{pid}/stat" in cell and "'Z'" in cell


def test_a_canceled_session_is_reported_without_a_connection():
    adapter = _adapter()
    _session(adapter, _FakeKernel(), canceled=True)
    assert adapter.status("x") == "canceled"


# ------------------------------------------------------------ logs/output
def test_logs_tail_the_remote_file():
    adapter = _adapter()
    _session(adapter, _FakeKernel())
    adapter._contents = lambda *args, **kwargs: {
        "content": "a\nb\n", "format": "text"}
    assert adapter.logs("x") == "a\nb\n"


def test_output_downloads_only_matching_files_and_releases(tmp_path,
                                                           monkeypatch):
    adapter = _adapter(output_dir="out")
    _session(adapter, _FakeKernel(), terminal=True)
    adapter._walk = lambda session, start: [
        "_spice/P1-abcd/out/a.json", "_spice/P1-abcd/out/b.txt"]
    adapter._contents = lambda *args, **kwargs: {
        "content": "{}", "format": "text"}
    deleted = []
    monkeypatch.setattr(api, "load_credentials",
                        lambda path: {"refresh_token": "r",
                                      "quota_project": "p"})
    monkeypatch.setattr(api, "delete_runtime",
                        lambda creds, name: deleted.append(name))
    saved = adapter.output("x", "*.json", str(tmp_path))
    assert [os.path.basename(path) for path in saved] == ["a.json"]
    assert (tmp_path / "out" / "a.json").read_text() == "{}"
    assert not (tmp_path / "out" / "b.txt").exists()
    assert deleted == ["runtimes/abc"]


def test_an_external_id_rebuilds_a_session_after_a_restart():
    adapter = _adapter()
    session = adapter._session("runtimes/abc|kernel-9|_spice/P1-abcd")
    assert session.runtime_name == "runtimes/abc"
    assert session.kernel_id == "kernel-9"
    assert session.root == "_spice/P1-abcd"


def test_a_file_that_vanished_before_the_download_is_skipped(tmp_path):
    adapter = _adapter(output_dir="out", keep_runtime=True)
    _session(adapter, _FakeKernel(), terminal=True)
    adapter._walk = lambda session, start: [
        "_spice/P1-abcd/out/a.json", "_spice/P1-abcd/out/b.txt"]

    def download(session, remote, target):
        if remote.endswith("b.txt"):
            raise FileNotFoundError(remote)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        open(target, "w").write("{}")

    adapter._download = download
    saved = adapter.output("x", "", str(tmp_path))
    assert [os.path.basename(path) for path in saved] == ["a.json"]


def test_cancel_kills_the_process_group_and_keeps_the_runtime():
    adapter = _adapter()
    kernel = _FakeKernel()
    _session(adapter, kernel)
    adapter.cancel("x")
    assert "killpg" in kernel.cells[0]
    assert adapter._sessions["x"].canceled is True


# ----------------------------------------------------------------- kernel
class _FakeWS:
    def __init__(self, messages):
        self.messages = messages
        self.sent = []

    def send(self, text):
        self.sent.append(json.loads(text))

    def recv(self):
        if not self.messages:
            raise FakeTimeout()
        return json.dumps(self.messages.pop(0))

    def settimeout(self, value):
        pass

    def close(self):
        pass


class FakeTimeout(Exception):
    pass


def _install_websocket(monkeypatch, ws):
    module = types.ModuleType("websocket")
    module.WebSocketTimeoutException = FakeTimeout
    module.create_connection = lambda url, **kwargs: ws
    monkeypatch.setitem(sys.modules, "websocket", module)


def test_kernel_execute_collects_output_until_idle(monkeypatch):
    ws = _FakeWS([])
    state = {"n": 0}

    # Build the three expected messages lazily around the generated msg id.
    def scripted():
        mid = ws.sent[-1]["header"]["msg_id"]
        state["n"] += 1
        if state["n"] == 1:
            return json.dumps({
                "header": {"msg_type": "stream"},
                "parent_header": {"msg_id": mid},
                "content": {"text": "hello\n"}})
        if state["n"] == 2:
            return json.dumps({
                "header": {"msg_type": "status"},
                "parent_header": {"msg_id": mid},
                "content": {"execution_state": "idle"}})
        if state["n"] == 3:
            return json.dumps({
                "header": {"msg_type": "execute_reply"},
                "parent_header": {"msg_id": mid},
                "content": {"status": "ok"}})
        raise FakeTimeout()

    ws.recv = scripted
    _install_websocket(monkeypatch, ws)
    kernel = _Kernel("https://runtime.example/", "token", "kernel-1")
    assert kernel.execute("print('hello')", timeout=2) == "hello\n"
    sent = ws.sent[0]
    assert sent["content"]["code"] == "print('hello')"


def test_kernel_execute_raises_on_a_cell_error(monkeypatch):
    ws = _FakeWS([])
    state = {"n": 0}

    def scripted():
        mid = ws.sent[-1]["header"]["msg_id"]
        state["n"] += 1
        if state["n"] == 1:
            return json.dumps({
                "header": {"msg_type": "execute_reply"},
                "parent_header": {"msg_id": mid},
                "content": {"status": "error", "evalue": "boom"}})
        if state["n"] == 2:
            return json.dumps({
                "header": {"msg_type": "status"},
                "parent_header": {"msg_id": mid},
                "content": {"execution_state": "idle"}})
        raise FakeTimeout()

    ws.recv = scripted
    _install_websocket(monkeypatch, ws)
    kernel = _Kernel("https://runtime.example/", "token", "kernel-1")
    with pytest.raises(AdapterError, match="boom"):
        kernel.execute("boom()", timeout=2)


# ---------------------------------------------------------------- registry
def test_the_registry_offers_colab_with_a_provider_account_field():
    entry = next(item for item in registry.schema()
                 if item["name"] == "colab")
    account = next(field for field in entry["fields"]
                   if field["name"] == "account")
    assert account["type"] == "account" and account["provider"] == "colab"
    assert any(field["name"] == "accelerator"
               and field["type"] == "select" for field in entry["fields"])
