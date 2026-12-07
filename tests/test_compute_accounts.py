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
        assert url.endswith("/security.OAuthService/ExchangeOAuthToken")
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


def test_netscape_cookies_are_normalized_and_filtered():
    text = (
        "# Netscape HTTP Cookie File\n"
        ".google.com\tTRUE\t/\tTRUE\t0\tSID\tabc\n"
        "#HttpOnly_.google.com\tTRUE\t/\tTRUE\t1800000000\tHSID\tdef\n"
        ".example.com\tTRUE\t/\tTRUE\t0\ttracker\tno\n")
    cookies, _ = colab.parse(text)
    by_name = {cookie["name"]: cookie for cookie in cookies}
    assert set(by_name) == {"SID", "HSID"}
    assert by_name["SID"]["expires"] == -1
    assert by_name["HSID"]["httpOnly"] is True
    assert by_name["HSID"]["expires"] == 1800000000


def test_a_playwright_state_keeps_origins_and_google_cookies():
    text = json.dumps({
        "cookies": [
            {"name": "SID", "value": "a", "domain": ".google.com",
             "path": "/", "expires": 1800000000, "sameSite": "no_restriction"},
            {"name": "other", "value": "b", "domain": ".ory.sh", "path": "/"},
        ],
        "origins": [{"origin": "https://colab.research.google.com"}],
    })
    prepared = colab.prepare_text(text)
    state = json.loads(prepared.files[accounts.COLAB_STATE])
    assert [cookie["name"] for cookie in state["cookies"]] == ["SID"]
    assert state["cookies"][0]["sameSite"] == "None"
    assert state["origins"][0]["origin"] == "https://colab.research.google.com"


def test_an_export_without_google_cookies_is_refused():
    with pytest.raises(ValueError, match="no Google cookies"):
        colab.parse(".example.com\tTRUE\t/\tTRUE\t0\tx\ty\n")


class _Page:
    def __init__(self, body, url="https://colab.research.google.com/"):
        self._body = body
        self._url = url

    def read(self, size=-1):
        return self._body

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None


def test_colab_names_the_account_from_the_google_bar(tmp_path, monkeypatch):
    state = tmp_path / "storage_state.json"
    state.write_text(json.dumps({"cookies": [
        {"name": "SID", "value": "a", "domain": ".google.com", "path": "/"}]}))
    body = (b'<a aria-label="Google Account: Ada Lovelace '
            b'(ada@example.org)" href="/"></a>')
    monkeypatch.setattr(colab.urllib.request, "urlopen",
                        lambda request, timeout=0: _Page(body))
    ok, detail, email = colab.check(str(state))
    assert ok and email == "ada@example.org"
    assert "Ada Lovelace" in detail


def test_colab_reports_a_signed_out_page(tmp_path, monkeypatch):
    state = tmp_path / "storage_state.json"
    state.write_text(json.dumps({"cookies": [
        {"name": "SID", "value": "a", "domain": ".google.com", "path": "/"}]}))
    body = (b'<a aria-label="Sign in" href="https://accounts.google.com/'
            b'ServiceLogin?passive=true"></a>')
    monkeypatch.setattr(colab.urllib.request, "urlopen",
                        lambda request, timeout=0: _Page(body))
    ok, detail, email = colab.check(str(state))
    assert not ok and not email and "signed out" in detail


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
            files={accounts.COLAB_STATE: b"{}"}), label="Google")
        await conn.commit()
        resolved = await accounts.resolve_exec(conn, db_path, "colab", {})
        assert resolved["colab_state"].endswith("storage_state.json")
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


def test_an_imported_cookie_jar_is_checked_when_asked(client, monkeypatch):
    _login(client)
    monkeypatch.setattr(colab, "check",
                        lambda path: (True, "signed in as ada", "ada@example.org"))
    made = client.post("/api/v1/admin/compute/accounts", json={
        "provider": "colab",
        "credentials": json.dumps({"cookies": [
            {"name": "SID", "value": "x", "domain": ".google.com",
             "path": "/"}]}),
    })
    assert made.status_code == 201, made.text
    account = made.json()["account"]
    assert account["last_status"] == "ok"
    assert account["username"] == "ada@example.org"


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
