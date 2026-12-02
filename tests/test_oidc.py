# SPDX-License-Identifier: AGPL-3.0-or-later

import base64
import json
import time
import urllib.parse

import pytest
from fastapi.testclient import TestClient

from sqlalchemy import select

from spice_monitor.auth import oidc
from spice_monitor.auth.passwords import hash_password
from spice_monitor.server.app import create_app
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import Audit, OidcState, User

from sync_store import add, fetch, update

ISSUER = "https://idp.example"
EMAIL = "ada@example.com"


def _jwt(claims: dict) -> str:
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode()
    return "header." + body.rstrip("=") + ".signature"


@pytest.fixture()
def provider(monkeypatch):
    monkeypatch.setenv("SPICE_OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("SPICE_OIDC_CLIENT_ID", "monitor")
    monkeypatch.setenv("SPICE_OIDC_CLIENT_SECRET", "s3cret")
    monkeypatch.setenv("SPICE_OIDC_REDIRECT_URI",
                       "https://monitor.example/api/v1/auth/oidc/callback")
    monkeypatch.setenv("SPICE_OIDC_LABEL", "Lab SSO")
    oidc.forget()

    calls = []
    claims = {"email": EMAIL, "email_verified": True, "name": "Ada Lovelace",
              "sub": "sub-1"}

    def fake(url, data=None, headers=None):
        calls.append((url, data, headers))
        if url.endswith("/.well-known/openid-configuration"):
            return {"authorization_endpoint": ISSUER + "/authorize",
                    "token_endpoint": ISSUER + "/token",
                    "userinfo_endpoint": ISSUER + "/userinfo"}
        if url.endswith("/token"):
            assert data["code"] == "code-1"
            return {"id_token": _jwt(claims), "access_token": "a"}
        if url.endswith("/userinfo"):
            return {"email": EMAIL, "email_verified": True}
        raise AssertionError(url)

    monkeypatch.setattr(oidc, "fetch_json", fake)
    yield calls, claims
    oidc.forget()


@pytest.fixture()
def client(tmp_path, provider):
    path = str(tmp_path / "o.db")
    init_sync(path)
    app = create_app(path, frontend_dir=str(tmp_path / "nf"), watch=False)
    with TestClient(app) as c:
        c.db_path = path
        yield c


def _state(url: str) -> str:
    return urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]


def test_status_and_start_are_refused_without_configuration(tmp_path, monkeypatch):
    for key in ("SPICE_OIDC_ISSUER", "SPICE_OIDC_CLIENT_ID",
                "SPICE_OIDC_CLIENT_SECRET", "SPICE_OIDC_REDIRECT_URI"):
        monkeypatch.delenv(key, raising=False)
    oidc.forget()
    path = str(tmp_path / "o.db")
    init_sync(path)
    app = create_app(path, frontend_dir=str(tmp_path / "nf"), watch=False)
    with TestClient(app) as c:
        assert c.get("/api/v1/auth/oidc/status").json()["enabled"] is False
        assert c.get("/api/v1/auth/oidc/start").status_code == 404


def test_callback_creates_the_user_and_opens_a_session(client):
    status = client.get("/api/v1/auth/oidc/status").json()
    assert status == {"enabled": True, "label": "Lab SSO"}
    start = client.get("/api/v1/auth/oidc/start").json()
    assert start["url"].startswith(ISSUER + "/authorize?")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(start["url"]).query)
    assert query["scope"] == ["openid email profile"]
    assert query["client_id"] == ["monitor"]

    back = client.get("/api/v1/auth/oidc/callback", params={
        "code": "code-1", "state": _state(start["url"])},
        follow_redirects=False)
    assert back.status_code in (302, 307)
    assert back.headers["location"] == "/"
    assert back.cookies.get("spice_session")
    me = client.get("/api/v1/auth/me").json()["user"]
    assert me["email"] == EMAIL and me["name"] == "Ada Lovelace"
    assert me["is_admin"] == 0

    actions = [row["action"] for row in
               fetch(client.db_path, select(Audit.action).order_by(Audit.id))]
    assert "auth.oidc_register" in actions and "auth.oidc_login" in actions


def test_a_state_minted_in_another_browser_is_refused(client):
    start = client.get("/api/v1/auth/oidc/start").json()
    client.cookies.clear()
    back = client.get("/api/v1/auth/oidc/callback", params={
        "code": "code-1", "state": _state(start["url"])},
        follow_redirects=False)
    assert back.status_code == 400


def test_a_state_is_single_use(client):
    start = client.get("/api/v1/auth/oidc/start").json()
    params = {"code": "code-1", "state": _state(start["url"])}
    client.get("/api/v1/auth/oidc/callback", params=params,
               follow_redirects=False)
    again = client.get("/api/v1/auth/oidc/callback", params=params,
                       follow_redirects=False)
    assert again.status_code == 400


def test_an_expired_state_is_refused(client):
    start = client.get("/api/v1/auth/oidc/start").json()
    update(client.db_path, OidcState, {"created_at": time.time() - 1000})
    back = client.get("/api/v1/auth/oidc/callback", params={
        "code": "code-1", "state": _state(start["url"])},
        follow_redirects=False)
    assert back.status_code == 400


def test_a_disabled_user_cannot_sign_in(client):
    add(client.db_path, User, id="u", email=EMAIL, name="Ada",
        password_hash=hash_password("x" * 12), is_admin=0, disabled=1,
        created_at=time.time())
    start = client.get("/api/v1/auth/oidc/start").json()
    back = client.get("/api/v1/auth/oidc/callback", params={
        "code": "code-1", "state": _state(start["url"])},
        follow_redirects=False)
    assert back.status_code == 403


def test_an_unverified_email_is_refused(client, provider):
    calls, claims = provider
    claims["email_verified"] = False
    start = client.get("/api/v1/auth/oidc/start").json()
    back = client.get("/api/v1/auth/oidc/callback", params={
        "code": "code-1", "state": _state(start["url"])},
        follow_redirects=False)
    assert back.status_code == 400
    assert client.get("/api/v1/auth/me").status_code == 401