# SPDX-License-Identifier: AGPL-3.0-or-later

"""Provider logins: storage, parsing, validation and job-time resolution."""

import json
import os

import pytest
from fastapi.testclient import TestClient

from spice_monitor.adapters.kaggle import KaggleAdapter
from spice_monitor.auth.passwords import hash_password
from spice_monitor.compute import accounts, colab, kaggle
from spice_monitor.compute.accounts import Prepared
from spice_monitor.server.app import create_app
from spice_monitor.store.db import connect, init_sync
from spice_monitor.store.models import User

from sync_store import add

PASSWORD = "correct horse battery"


async def _db(tmp_path):
    db_path = str(tmp_path / "m.db")
    init_sync(db_path)
    return db_path


def test_a_key_file_is_rewritten_to_just_username_and_key():
    prepared = kaggle.prepare_text(
        '{"username": "ada", "key": "secret", "extra": "drop me"}', "key")
    assert prepared.username == "ada"
    assert prepared.kind == "key"
    body = json.loads(prepared.files[accounts.KAGGLE_JSON])
    assert body == {"username": "ada", "key": "secret"}


def test_a_token_inside_kaggle_json_is_stored_as_a_token(monkeypatch):
    monkeypatch.setattr(kaggle, "introspect", lambda token: "ada")
    prepared = kaggle.prepare_text(json.dumps({
        "username": "ada", "key": "KGAT_" + "f" * 32}), "key")
    assert prepared.kind == "token"
    assert accounts.KAGGLE_TOKEN in prepared.files


def test_an_oauth_bundle_keeps_its_refresh_token():
    prepared = kaggle.prepare_text(json.dumps({
        "refresh_token": "KGRT_x", "access_token": "KGAT_" + "a" * 32,
        "username": "ada"}), "auto")
    assert prepared.kind == "oauth" and prepared.username == "ada"
    assert json.loads(prepared.files[accounts.KAGGLE_OAUTH])["refresh_token"] \
        == "KGRT_x"


def test_a_bare_token_would_probe_kaggle(monkeypatch):
    called = []
    monkeypatch.setattr(kaggle, "introspect", lambda token: called.append(token)
                        or "ada")
    prepared = kaggle.prepare_text("KGAT_" + "b" * 32)
    assert prepared.kind == "token" and prepared.username == "ada"
    assert called == ["KGAT_" + "b" * 32]


def test_a_shell_assignment_is_read_as_a_token(monkeypatch):
    monkeypatch.setattr(kaggle, "introspect", lambda token: "ada")
    prepared = kaggle.prepare_text("KAGGLE_API_TOKEN=KGAT_" + "c" * 32)
    assert prepared.files[accounts.KAGGLE_TOKEN].decode().strip() \
        == "KGAT_" + "c" * 32


def test_an_unrecognised_paste_says_what_is_accepted():
    with pytest.raises(ValueError, match="token, kaggle.json"):
        kaggle.prepare_text("hello")


def test_an_oauth_exchange_saves_the_fields_kagglesdk_reads(monkeypatch):
    def fake_rpc(url, body, headers=None):
        # The website answers this path with an empty 400; only the API host
        # exchanges the code.
        assert url == ("https://api.kaggle.com/v1/"
                       "security.OAuthService/ExchangeOAuthToken")
        return 200, {"refreshToken": "KGRT_x", "accessToken": "KGAT_" + "d" * 32,
                     "expiresIn": 3600, "username": "ada"}

    monkeypatch.setattr(kaggle, "_rpc", fake_rpc)
    prepared = kaggle.exchange("code", "verifier")
    body = json.loads(prepared.files[accounts.KAGGLE_OAUTH])
    assert body["refresh_token"] == "KGRT_x"
    assert body["username"] == "ada"
    assert body["access_token_expiration"]


def test_a_failed_exchange_keeps_the_reason(monkeypatch):
    monkeypatch.setattr(kaggle, "_rpc",
                        lambda url, body, headers=None:
                        (400, {"error_description": "bad code"}))
    with pytest.raises(ValueError, match="bad code"):
        kaggle.exchange("code", "verifier")


def test_an_api_error_wrapped_in_error_keeps_its_message(monkeypatch):
    monkeypatch.setattr(kaggle, "_rpc",
                        lambda url, body, headers=None:
                        (400, {"error": {"code": 400,
                                         "message": "Code too small: x",
                                         "status": "INVALID_ARGUMENT"}}))
    with pytest.raises(ValueError, match="Code too small"):
        kaggle.exchange("x", "verifier")


def test_the_adapter_values_do_not_touch_the_host_login(tmp_path):
    folder = tmp_path / "home" / ".kaggle"
    folder.mkdir(parents=True)
    (folder / "kaggle.json").write_text(
        json.dumps({"username": "ada", "key": "secret"}))
    assert kaggle.adapter_config(str(folder)) == {
        "username": "ada", "key": "secret", "token": ""}


def test_the_adapter_environment_points_home_and_config_at_the_account(
        tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", "/host-home")
    folder = tmp_path / "home" / ".kaggle"
    folder.mkdir(parents=True)
    (folder / "access_token").write_text("KGAT_" + "e" * 32)
    adapter = KaggleAdapter("owner/kernel", config_dir=str(folder),
                            home=str(tmp_path / "home"))
    env = adapter._env(False)
    assert env["HOME"] == str(tmp_path / "home")
    assert env["KAGGLE_CONFIG_DIR"] == str(folder)
    assert env["KAGGLE_API_TOKEN"] == "KGAT_" + "e" * 32


def test_the_python_api_uses_the_account_without_authenticating_the_host(
        tmp_path, monkeypatch):
    kaggle_api = pytest.importorskip("kaggle.api.kaggle_api_extended")
    folder = tmp_path / "home" / ".kaggle"
    folder.mkdir(parents=True)
    (folder / "kaggle.json").write_text(
        json.dumps({"username": "ada", "key": "secret"}))

    def refuse(self):
        raise AssertionError("authenticate() would read the host's ~/.kaggle")

    monkeypatch.setattr(kaggle_api.KaggleApi, "authenticate", refuse)
    adapter = KaggleAdapter("owner/kernel", config_dir=str(folder),
                            username="ada")
    api = adapter._python_api()
    assert api.config_values["username"] == "ada"
    assert api.config_values["key"] == "secret"


def test_an_adc_file_keeps_its_refresh_token_and_quota_project():
    prepared = colab.prepare_text(json.dumps({
        "type": "authorized_user", "client_id": "cid",
        "client_secret": "secret", "refresh_token": "rt",
        "quota_project_id": "my-project"}))
    assert prepared.kind == "adc"
    creds = json.loads(prepared.files[accounts.COLAB_CREDENTIALS])
    assert creds["refresh_token"] == "rt"
    assert creds["quota_project"] == "my-project"
    assert creds["method"] == "adc"


def test_the_form_project_overrides_the_adc_default():
    prepared = colab.prepare_text(json.dumps({
        "type": "authorized_user", "refresh_token": "rt",
        "quota_project_id": "from-file"}), "from-form")
    creds = json.loads(prepared.files[accounts.COLAB_CREDENTIALS])
    assert creds["quota_project"] == "from-form"


def test_colab_refuses_credentials_without_a_project():
    with pytest.raises(ValueError, match="quota project"):
        colab.prepare_text(json.dumps({
            "type": "authorized_user", "refresh_token": "rt"}))


def test_a_service_account_key_is_refused():
    with pytest.raises(ValueError, match="service account"):
        colab.prepare_text(json.dumps({
            "type": "service_account", "private_key": "x",
            "client_email": "robot@example.org"}))


def test_colab_sign_in_uses_a_loopback_listener_and_pkce():
    state, verifier, redirect, url = colab.start_login()
    try:
        assert state and verifier
        assert redirect.startswith("http://127.0.0.1:") and redirect.endswith("/")
        assert "764086051850-" in url and "colaboratory" in url
        assert "code_challenge=" in url and "code_challenge_method=S256" in url
    finally:
        colab.drop_login(state)


def test_the_loopback_listener_captures_the_code():
    import http.client
    import urllib.parse

    state, _, redirect, _ = colab.start_login()
    port = urllib.parse.urlparse(redirect).port
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", f"/?code=abc&state={state}")
        response = connection.getresponse()
        assert response.status == 200
        response.read()
    finally:
        connection.close()
    assert colab.callback_status(state)["status"] == "ready"
    assert colab.take_code(state) == "abc"
    assert colab.callback_status(state)["status"] == "manual"


def test_a_colab_exchange_stores_the_refresh_token(monkeypatch):
    calls = []

    def fake_post(fields):
        calls.append(fields)
        return 200, {"access_token": "at", "expires_in": 3600,
                     "refresh_token": "rt", "scope": "openid email"}

    monkeypatch.setattr(colab, "_post_form", fake_post)
    monkeypatch.setattr(colab, "_userinfo", lambda token: "ada@example.org")
    prepared = colab.exchange("code", "my-project", "verifier",
                              "http://127.0.0.1:8765/")
    assert calls[0]["grant_type"] == "authorization_code"
    assert calls[0]["redirect_uri"] == "http://127.0.0.1:8765/"
    assert calls[0]["code_verifier"] == "verifier"
    assert prepared.username == "ada@example.org"
    creds = json.loads(prepared.files[accounts.COLAB_CREDENTIALS])
    assert creds["refresh_token"] == "rt"
    assert creds["quota_project"] == "my-project"


def test_colab_check_reports_the_tier_and_eligible_accelerators(
        tmp_path, monkeypatch):
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps({
        "method": "adc", "refresh_token": "rt", "quota_project": "my-project"}))
    monkeypatch.setattr(
        colab, "_post_form",
        lambda fields: (200, {"access_token": "at", "expires_in": 3600}))

    def fake_request(creds, method, route, body=None, query=None,
                     timeout=120):
        assert creds["quota_project"] == "my-project"
        if route.endswith("/subscription"):
            return 200, {"tier": "SUBSCRIPTION_TIER_FREE"}
        return 200, {"runtimeSpecs": [
            {"key": {"variant": "VARIANT_CPU", "accelerator": "NONE"},
             "eligible": True},
            {"key": {"variant": "VARIANT_GPU", "accelerator": "T4"},
             "eligible": True},
            {"key": {"variant": "VARIANT_GPU", "accelerator": "A100"},
             "eligible": False},
        ]}

    monkeypatch.setattr(colab, "_request", fake_request)
    monkeypatch.setattr(colab, "_userinfo", lambda token: "ada@example.org")
    ok, detail, email = colab.check(str(path))
    assert ok and email == "ada@example.org"
    assert "free tier" in detail and "CPU" in detail and "T4" in detail
    assert "A100" not in detail


def test_colab_check_names_a_disabled_api(tmp_path, monkeypatch):
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps({
        "method": "oauth", "refresh_token": "rt", "quota_project": "bad"}))
    monkeypatch.setattr(
        colab, "_post_form",
        lambda fields: (200, {"access_token": "at", "expires_in": 3600}))
    monkeypatch.setattr(colab, "_userinfo", lambda token: "ada@example.org")

    def disabled(creds):
        raise ValueError("the Colab API is disabled — enable the Colab API")

    monkeypatch.setattr(colab, "_detail", disabled)
    ok, detail, _ = colab.check(str(path))
    assert not ok and "enable the Colab API" in detail


def test_colab_check_reports_a_revoked_refresh_token(tmp_path, monkeypatch):
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps({
        "method": "oauth", "refresh_token": "gone", "quota_project": "p"}))
    monkeypatch.setattr(colab, "_post_form",
                        lambda fields: (400, {"error": "invalid_grant"}))
    ok, detail, _ = colab.check(str(path))
    assert not ok and "invalid_grant" in detail


async def test_a_created_account_never_returns_a_secret(tmp_path):
    db_path = await _db(tmp_path)
    async with connect(db_path) as conn:
        made = await accounts.create(conn, db_path, "kaggle", Prepared(
            kind="key", username="ada",
            files={accounts.KAGGLE_JSON: b'{"username":"ada","key":"x"}'}),
            label="Work")
        await conn.commit()
        view = accounts.public(db_path, made)
        assert view["label"] == "Work" and view["is_default"] is True
        assert view["kind"] == "key"
        assert "key" not in view and "secret" not in json.dumps(view)
        assert os.stat(os.path.join(
            accounts.account_dir(db_path, made["id"]),
            accounts.KAGGLE_JSON)).st_mode & 0o777 == 0o600


async def test_the_first_account_is_the_default_and_deletion_promotes(
        tmp_path):
    db_path = await _db(tmp_path)
    async with connect(db_path) as conn:
        first = await accounts.create(conn, db_path, "kaggle", Prepared(
            username="a", files={accounts.KAGGLE_JSON: b"{}"}), label="A")
        second = await accounts.create(conn, db_path, "kaggle", Prepared(
            username="b", files={accounts.KAGGLE_JSON: b"{}"}), label="B")
        assert first["is_default"] == 1 and second["is_default"] == 0
        assert (await accounts.default_for(conn, "kaggle"))["id"] == first["id"]
        await accounts.remove(conn, db_path, first["id"])
        await conn.commit()
        assert (await accounts.default_for(conn, "kaggle"))["id"] == second["id"]
        assert not os.path.exists(accounts.account_dir(db_path, first["id"]))
        assert await accounts.get(conn, first["id"]) is None


async def test_a_duplicate_label_is_suffixed(tmp_path):
    db_path = await _db(tmp_path)
    async with connect(db_path) as conn:
        await accounts.create(conn, db_path, "kaggle", Prepared(
            files={accounts.KAGGLE_JSON: b"{}"}), label="Work")
        second = await accounts.create(conn, db_path, "kaggle", Prepared(
            files={accounts.KAGGLE_JSON: b"{}"}), label="Work")
        assert second["label"] == "Work (2)"
        await conn.commit()


async def test_resolve_exec_uses_the_named_default_or_host_login(tmp_path):
    db_path = await _db(tmp_path)
    async with connect(db_path) as conn:
        made = await accounts.create(conn, db_path, "kaggle", Prepared(
            username="ada", files={accounts.KAGGLE_JSON: b"{}"}), label="Work")
        await conn.commit()

        assert await accounts.resolve_exec(conn, db_path, "kaggle", {}) == {
            "account_id": made["id"], "account_label": "Work",
            "account_username": "ada",
            "kaggle_home": accounts.kaggle_home(db_path, made["id"]),
            "kaggle_config_dir": accounts.kaggle_config_dir(
                db_path, made["id"]),
        }
        picked = await accounts.resolve_exec(conn, db_path, "kaggle",
                                             {"account": "Work"})
        assert picked["account_id"] == made["id"]
        # No account for another provider means the old host login stays.
        assert await accounts.resolve_exec(conn, db_path, "colab", {}) == {}
        with pytest.raises(ValueError, match="not found"):
            await accounts.resolve_exec(conn, db_path, "kaggle",
                                        {"account": "missing"})


async def test_resolve_exec_refuses_the_wrong_provider(tmp_path):
    db_path = await _db(tmp_path)
    async with connect(db_path) as conn:
        made = await accounts.create(conn, db_path, "colab", Prepared(
            files={accounts.COLAB_CREDENTIALS:
                   b'{"method":"oauth","refresh_token":"rt"}'}),
            label="Google")
        await conn.commit()
        resolved = await accounts.resolve_exec(conn, db_path, "colab", {})
        assert resolved["colab_credentials"].endswith("credentials.json")
        with pytest.raises(ValueError, match="colab account"):
            await accounts.resolve_exec(conn, db_path, "kaggle",
                                        {"account": made["id"]})


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "m.db")
    init_sync(db_path)
    add(db_path, User, id="root", email="root@x", name="root",
        password_hash=hash_password(PASSWORD), is_admin=1, created_at=0)
    add(db_path, User, id="u1", email="a@b", name="a",
        password_hash=hash_password(PASSWORD), is_admin=0, created_at=0)
    app = create_app(db_path, frontend_dir=str(tmp_path / "nofront"),
                     watch=False)
    with TestClient(app) as c:
        yield c


def _login(client, email="root@x"):
    response = client.post("/api/v1/auth/login",
                           json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text


def test_the_api_stores_accounts_and_hides_the_secret(client):
    _login(client)
    made = client.post("/api/v1/admin/compute/accounts", json={
        "provider": "kaggle",
        "label": "Work",
        "kind": "key",
        "credentials": json.dumps({"username": "ada", "key": "secret"}),
        "check": False,
    })
    assert made.status_code == 201, made.text
    account = made.json()["account"]
    assert account["label"] == "Work" and account["username"] == "ada"
    assert "secret" not in made.text

    listed = client.get("/api/v1/admin/compute/accounts").json()["accounts"]
    assert [item["id"] for item in listed] == [account["id"]]
    adapters = client.get("/api/v1/exec/adapters").json()
    assert adapters["accounts"][0]["label"] == "Work"

    renamed = client.patch(
        f"/api/v1/admin/compute/accounts/{account['id']}",
        json={"label": "Personal"})
    assert renamed.json()["account"]["label"] == "Personal"

    removed = client.delete(f"/api/v1/admin/compute/accounts/{account['id']}",
                            headers={"Content-Type": "application/json"})
    assert removed.status_code == 200, removed.text
    assert client.get(
        "/api/v1/admin/compute/accounts").json()["accounts"] == []


def test_only_an_administrator_manages_compute_accounts(client):
    _login(client, "a@b")
    assert client.get(
        "/api/v1/admin/compute/accounts").status_code == 403


def test_an_imported_adc_file_is_checked_when_asked(client, monkeypatch):
    _login(client)
    monkeypatch.setattr(
        colab, "check",
        lambda path: (True, "free tier · eligible: CPU, T4", "ada@example.org"))
    made = client.post("/api/v1/admin/compute/accounts", json={
        "provider": "colab",
        "quota_project": "my-project",
        "credentials": json.dumps({
            "type": "authorized_user", "refresh_token": "rt"}),
    })
    assert made.status_code == 201, made.text
    account = made.json()["account"]
    assert account["last_status"] == "ok" and account["kind"] == "adc"
    assert account["username"] == "ada@example.org"


def test_a_colab_login_round_trip(client, monkeypatch):
    _login(client)
    started = client.post("/api/v1/admin/compute/colab/login",
                          json={"quota_project": "my-project"})
    assert started.status_code == 200, started.text
    state = started.json()["state"]
    assert "accounts.google.com" in started.json()["url"]

    monkeypatch.setattr(
        "spice_monitor.server.api.compute.colab.exchange",
        lambda code, project, verifier="", redirect="": Prepared(
            kind="oauth", username="ada@example.org",
            files={accounts.COLAB_CREDENTIALS:
                   b'{"method":"oauth","refresh_token":"rt"}'}))
    monkeypatch.setattr(
        "spice_monitor.server.api.compute.colab.check",
        lambda path: (True, "free tier · eligible: CPU", "ada@example.org"))
    finished = client.post(f"/api/v1/admin/compute/colab/login/{state}",
                           json={"code": "abc", "label": "Google"})
    assert finished.status_code == 200, finished.text
    account = finished.json()["account"]
    assert account["kind"] == "oauth" and account["last_status"] == "ok"
    assert account["username"] == "ada@example.org"


def test_a_colab_login_finishes_from_the_listener(client, monkeypatch):
    import http.client
    import urllib.parse

    _login(client)
    started = client.post("/api/v1/admin/compute/colab/login",
                          json={"quota_project": "my-project"}).json()
    state, url = started["state"], started["url"]
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    port = urllib.parse.urlparse(query["redirect_uri"][0]).port
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", f"/?code=captured&state={state}")
        connection.getresponse().read()
    finally:
        connection.close()

    status = client.get(f"/api/v1/admin/compute/colab/login/{state}")
    assert status.json()["status"] == "ready"

    seen = []
    monkeypatch.setattr(
        "spice_monitor.server.api.compute.colab.exchange",
        lambda code, project, verifier="", redirect="":
        seen.append((code, project)) or Prepared(
            kind="oauth", username="ada@example.org",
            files={accounts.COLAB_CREDENTIALS:
                   b'{"method":"oauth","refresh_token":"rt"}'}))
    monkeypatch.setattr(
        "spice_monitor.server.api.compute.colab.check",
        lambda path: (True, "free tier · eligible: CPU", "ada@example.org"))
    finished = client.post(f"/api/v1/admin/compute/colab/login/{state}",
                           json={"label": "Google"})
    assert finished.status_code == 200, finished.text
    assert seen == [("captured", "my-project")]


def test_the_kaggle_login_round_trip(client, monkeypatch):
    _login(client)
    started = client.post("/api/v1/admin/compute/kaggle/login", json={})
    assert started.status_code == 200
    state = started.json()["state"]
    assert "oauth2/authorize" in started.json()["url"]

    monkeypatch.setattr(
        "spice_monitor.server.api.compute.kaggle.exchange",
        lambda code, verifier: Prepared(
            kind="oauth", username="ada",
            files={accounts.KAGGLE_OAUTH: b'{"refresh_token":"x"}'}))
    finished = client.post(f"/api/v1/admin/compute/kaggle/login/{state}",
                           json={"code": "abc", "label": "Work"})
    assert finished.status_code == 200, finished.text
    account = finished.json()["account"]
    assert account["kind"] == "oauth" and account["username"] == "ada"
    assert account["last_status"] == "ok"

    # The state is spent.
    again = client.post(f"/api/v1/admin/compute/kaggle/login/{state}",
                        json={"code": "abc"})
    assert again.status_code == 400
