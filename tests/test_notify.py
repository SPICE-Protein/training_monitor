# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from spice_monitor.auth.passwords import hash_password
from spice_monitor.exec.executor import JobRunner
from spice_monitor.exec.flow import notify
from spice_monitor.server.app import create_app
from spice_monitor.store import runs as runs_store
from spice_monitor.store.db import connect, init_sync
from spice_monitor.store.models import Setting, User

from sync_store import add, run as run_async

PASSWORD = "correct horse battery"


class _Sink(BaseHTTPRequestHandler):
    """Records each POST, so a test can read what was sent and how."""

    received: list = []
    headers: list = []

    def do_POST(self):  # noqa: N802 - http.server naming
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length)
        _Sink.headers.append(dict(self.headers))
        try:
            _Sink.received.append(json.loads(body or b"{}"))
        except ValueError:
            _Sink.received.append(body.decode("utf-8", "replace"))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):  # keep the test output quiet
        pass


@pytest.fixture()
def sink():
    _Sink.received = []
    _Sink.headers = []
    server = HTTPServer(("127.0.0.1", 0), _Sink)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/hook"
    server.shutdown()
    server.server_close()


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "m.db")
    init_sync(db_path)
    add(db_path, User, id="u1", email="a@b", name="a",
        password_hash=hash_password(PASSWORD), is_admin=0,
        created_at=time.time())
    add(db_path, User, id="root", email="root@x", name="r",
        password_hash=hash_password(PASSWORD), is_admin=1,
        created_at=time.time())
    app = create_app(db_path, frontend_dir=str(tmp_path / "nofront"), watch=False)
    with TestClient(app) as c:
        c.post("/api/v1/auth/login", json={"email": "a@b", "password": PASSWORD})
        yield c


def _login(client, email):
    client.cookies.clear()
    r = client.post("/api/v1/auth/login", json={"email": email,
                                                "password": PASSWORD})
    assert r.status_code == 200, r.text


def _project(client) -> str:
    org = client.post("/api/v1/orgs", json={"slug": "lab", "name": "Lab"}).json()
    return client.post("/api/v1/projects", json={
        "org_id": org["id"], "slug": "posttrain", "name": "Posttrain"}).json()["id"]


def _set_channels(client, channels) -> None:
    add(client.app.state.db_path, Setting, key="alerts",
        value=json.dumps(channels), updated_at=time.time())


def test_a_webhook_gets_the_payload_and_slack_gets_text(sink):
    notify.send(sink, "hello", {"protein": "1hyq"})
    assert _Sink.received[-1] == {"protein": "1hyq", "text": "hello"}
    notify.send("slack:" + sink, "hi", {})
    assert _Sink.received[-1] == {"text": "hi"}


def test_a_dead_target_raises():
    with pytest.raises(OSError):
        notify.send("http://127.0.0.1:9/nope", "x", {}, timeout=1)


def test_an_unknown_target_is_refused():
    with pytest.raises(OSError):
        notify.send("ftp://example.org/x", "x", {})


def test_the_other_channel_payloads(sink):
    notify.send({"type": "discord", "url": sink}, "hi", {})
    assert _Sink.received[-1] == {"content": "hi"}
    notify.send({"type": "teams", "url": sink}, "hi", {})
    assert _Sink.received[-1] == {"text": "hi"}
    notify.send({"type": "feishu", "url": sink}, "hi", {})
    assert _Sink.received[-1] == {"msg_type": "text",
                                  "content": {"text": "hi"}}
    notify.send({"type": "dingtalk", "url": sink}, "hi", {})
    assert _Sink.received[-1] == {"msgtype": "text",
                                  "text": {"content": "hi"}}
    notify.send({"type": "wecom", "url": sink}, "hi", {})
    assert _Sink.received[-1] == {"msgtype": "text",
                                  "text": {"content": "hi"}}


def test_a_webhook_can_carry_headers(sink):
    notify.send({"type": "webhook", "url": sink,
                 "headers": "Authorization: Bearer x\nBad name: y"}, "hi", {})
    assert _Sink.headers[-1]["Authorization"] == "Bearer x"
    assert "Bad name" not in _Sink.headers[-1]


def test_ntfy_and_gotify_use_their_tokens(sink):
    notify.send({"type": "ntfy", "url": sink, "token": "t"}, "hi", {})
    assert _Sink.received[-1] == "hi"
    assert _Sink.headers[-1]["Authorization"] == "Bearer t"
    notify.send({"type": "gotify", "url": sink, "token": "tok"}, "hi", {})
    assert _Sink.received[-1]["message"] == "hi"
    assert _Sink.headers[-1]["X-Gotify-Key"] == "tok"


def test_email_uses_the_smtp_document(monkeypatch):
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            self.host, self.port, self.tls, self.login_pair = host, port, False, None

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self):
            self.tls = True

        def login(self, user, password):
            self.login_pair = (user, password)

        def send_message(self, message):
            sent.append(message)

    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    notify.send({"type": "email", "to": "ops@x.org, lead@x.org"}, "run done",
                {}, smtp={"host": "mail.x.org", "port": 587,
                          "security": "starttls", "user": "bot",
                          "password": "pw", "sender": "bot@x.org"})
    message = sent[-1]
    assert message["Subject"] == "run done"
    assert message["To"] == "ops@x.org, lead@x.org"
    assert message["From"] == "bot@x.org"


def test_email_without_smtp_explains_where_to_configure_it():
    with pytest.raises(OSError, match="Admin"):
        notify.send({"type": "email", "to": "ops@x.org"}, "hi", {})


def test_a_channel_needs_its_required_fields():
    with pytest.raises(ValueError, match="URL is required"):
        notify.normalize_channel({"type": "slack", "name": "ops"})
    with pytest.raises(ValueError, match="unknown alert type"):
        notify.normalize_channel({"type": "carrier-pigeon"})


def test_every_channel_is_tested_from_settings(client, sink):
    _login(client, "root@x")
    r = client.post("/api/v1/admin/alerts",
                    json={"name": "Ops Slack", "type": "slack", "url": sink})
    assert r.status_code == 201, r.text
    channel = r.json()["channel"]
    r = client.post(f"/api/v1/admin/alerts/{channel['id']}/test", json={})
    assert r.status_code == 200, r.text
    assert _Sink.received[-1] == {"text": "SPICE Monitor test alert"}

    listed = client.get("/api/v1/admin/alerts").json()
    assert listed["channels"][0]["name"] == "Ops Slack"
    assert {c["name"] for c in listed["catalog"]} >= {"webhook", "email",
                                                      "slack", "telegram"}

    r = client.put(f"/api/v1/admin/alerts/{channel['id']}",
                   json={"name": "Renamed", "type": "slack", "url": sink})
    assert r.status_code == 200 and r.json()["channel"]["name"] == "Renamed"
    assert client.delete(f"/api/v1/admin/alerts/{channel['id']}",
                         headers={"Content-Type": "application/json"}
                         ).status_code == 200
    assert client.get("/api/v1/admin/alerts").json()["channels"] == []


def test_the_project_test_sends_to_every_channel(client, sink):
    pid = _project(client)
    _set_channels(client, [
        {"id": "one", "name": "Ops", "type": "slack", "url": sink},
        {"id": "two", "name": "Team", "type": "teams", "url": sink},
    ])
    r = client.post(f"/api/v1/projects/{pid}/notifications/test", json={})
    assert r.status_code == 201, r.text
    assert len(_Sink.received) == 2
    assert {row["status"] for row in r.json()["results"]} == {"sent"}
    assert {row["target"] for row in r.json()["results"]} == {
        "slack:" + sink, "teams:" + sink}


def test_without_channels_the_test_says_so(client):
    pid = _project(client)
    r = client.post(f"/api/v1/projects/{pid}/notifications/test", json={})
    assert r.status_code == 400
    assert "configured" in r.text


def test_a_broken_channel_is_recorded_and_reported(client):
    pid = _project(client)
    _set_channels(client, [{"id": "x", "name": "Dead", "type": "webhook",
                            "url": "http://127.0.0.1:9/x"}])
    r = client.post(f"/api/v1/projects/{pid}/notifications/test", json={})
    assert r.status_code == 502
    rows = client.get(f"/api/v1/projects/{pid}/notifications").json()["notifications"]
    assert rows[0]["status"] == "failed"
    assert rows[0]["error"]


def test_the_executor_fans_out_to_every_channel(client, sink):
    pid = _project(client)
    db_path = client.app.state.db_path
    _set_channels(client, [
        {"id": "a", "name": "Ops", "type": "slack", "url": sink},
        {"id": "b", "name": "Team", "type": "teams", "url": sink},
    ])
    runner = JobRunner(db_path, pid, "job", None, None, {}, {},
                       project_label="posttrain")

    async def go():
        async with connect(db_path) as conn:
            run_id = await runs_store.upsert(conn, pid, "1hyq", name="1HYQ")
            await conn.commit()
            await runner._side_effects("1hyq", {
                "decision": "next_protein", "reason": "max episodes reached",
                "annotations": [], "notifications": [{"target": "ignored"}],
            })
            return run_id

    run_id = run_async(go())

    assert len(_Sink.received) == 2
    assert "1hyq" in _Sink.received[0]["text"]
    assert "next_protein" in _Sink.received[0]["text"]
    notes = client.get(f"/api/v1/projects/{pid}/notifications").json()["notifications"]
    assert {row["run_id"] for row in notes} == {run_id}
    assert {row["status"] for row in notes} == {"sent"}

def test_the_channel_catalog_is_served_for_the_form(client):
    names = {c["name"] for c in
             client.get("/api/v1/alerts/channels").json()["channels"]}
    assert {"webhook", "email", "slack", "discord", "teams", "telegram",
            "ntfy", "gotify", "feishu", "dingtalk", "wecom"} <= names


def test_admin_smtp_never_returns_the_password(client, monkeypatch):
    _login(client, "root@x")
    r = client.put("/api/v1/admin/smtp", json={
        "host": "mail.x.org", "port": 587, "security": "starttls",
        "user": "bot", "sender": "bot@x.org", "password": "pw"})
    assert r.status_code == 200, r.text
    assert r.json()["has_password"] is True
    assert "password" not in r.json()
    assert "password" not in client.get("/api/v1/admin/smtp").json()

    captured = {}

    def fake_send(target, text, payload, timeout=8, smtp=None):
        captured.update(target=target, smtp=smtp)

    monkeypatch.setattr(notify, "send", fake_send)
    r = client.post("/api/v1/admin/smtp/test", json={"to": "ops@x.org"})
    assert r.status_code == 200, r.text
    assert captured["target"] == {"type": "email", "to": "ops@x.org"}
    assert captured["smtp"]["host"] == "mail.x.org"
    assert captured["smtp"]["password"] == "pw"


def test_smtp_test_without_a_server_is_a_400(client):
    _login(client, "root@x")
    client.put("/api/v1/admin/smtp", json={"host": ""})
    r = client.post("/api/v1/admin/smtp/test", json={"to": "ops@x.org"})
    assert r.status_code == 400
