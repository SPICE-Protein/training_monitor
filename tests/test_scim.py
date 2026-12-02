# SPDX-License-Identifier: AGPL-3.0-or-later

import time

import pytest
from fastapi.testclient import TestClient

from sqlalchemy import select

from spice_monitor.auth.passwords import hash_password
from spice_monitor.server.app import create_app
from spice_monitor.store.db import init_sync
from spice_monitor.store.models import ApiToken, AuthSession, Project, User

from sync_store import add, count, first

TOKEN = "scim-test-token"
HEADERS = {"Authorization": "Bearer " + TOKEN}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SPICE_SCIM_TOKEN", TOKEN)
    path = str(tmp_path / "s.db")
    init_sync(path)
    add(path, User, id="admin", email="admin@x", name="Admin",
        password_hash=hash_password("adminpass1"), is_admin=1,
        created_at=time.time())
    app = create_app(path, frontend_dir=str(tmp_path / "nf"), watch=False)
    with TestClient(app) as c:
        c.db_path = path
        yield c


def test_an_unset_token_hides_the_endpoint(tmp_path, monkeypatch):
    monkeypatch.delenv("SPICE_SCIM_TOKEN", raising=False)
    path = str(tmp_path / "n.db")
    init_sync(path)
    app = create_app(path, frontend_dir=str(tmp_path / "nf"), watch=False)
    with TestClient(app) as c:
        assert c.get("/scim/v2/Users", headers=HEADERS).status_code == 404


def test_a_wrong_token_is_rejected(client):
    assert client.get("/scim/v2/Users").status_code == 401
    assert client.get("/scim/v2/Users", headers={
        "Authorization": "Bearer nope"}).status_code == 401


def test_create_list_filter_patch_and_deactivate(client):
    made = client.post("/scim/v2/Users", headers=HEADERS, json={
        "userName": "grace@x", "displayName": "Grace Hopper",
        "password": "gracepass1"})
    assert made.status_code == 201
    body = made.json()
    assert body["userName"] == "grace@x"
    assert body["active"] is True
    assert body["schemas"][0].endswith("User")
    user_id = body["id"]

    listed = client.get('/scim/v2/Users?filter=userName eq "grace@x"',
                        headers=HEADERS).json()
    assert listed["totalResults"] == 1
    assert listed["Resources"][0]["id"] == user_id

    patched = client.patch(f"/scim/v2/Users/{user_id}", headers=HEADERS, json={
        "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
        "Operations": [{"op": "replace", "path": "active", "value": False}]})
    assert patched.status_code == 200 and patched.json()["active"] is False
    assert client.get(f"/scim/v2/Users/{user_id}", headers=HEADERS).json()[
        "active"] is False

    assert first(client.db_path, select(User.disabled)
                 .where(User.id == user_id))["disabled"] == 1


def test_deactivation_drops_sessions_and_tokens(client):
    made = client.post("/scim/v2/Users", headers=HEADERS, json={
        "userName": "linus@x", "password": "linuspass1"}).json()
    uid = made["id"]
    add(client.db_path, AuthSession, id="s", user_id=uid, token_hash="h",
        created_at=0, expires_at=time.time() + 1000)
    add(client.db_path, ApiToken, id="t", user_id=uid, name="ci",
        token_hash="h2", prefix="p", created_at=0)

    assert client.delete(f"/scim/v2/Users/{uid}",
                         headers=HEADERS).status_code == 204
    assert count(client.db_path, AuthSession, AuthSession.user_id == uid) == 0
    assert count(client.db_path, ApiToken, ApiToken.user_id == uid) == 0


def test_duplicate_and_missing_users_report_scim_errors(client):
    client.post("/scim/v2/Users", headers=HEADERS,
                json={"userName": "dup@x", "password": "duppass12"})
    clash = client.post("/scim/v2/Users", headers=HEADERS,
                        json={"userName": "DUP@x", "password": "duppass12"})
    assert clash.status_code == 409
    assert clash.json()["schemas"][0].endswith("Error")
    assert client.get("/scim/v2/Users/nope", headers=HEADERS).status_code == 404
    assert client.post("/scim/v2/Users", headers=HEADERS,
                       json={"userName": "not-an-email"}).status_code == 400


def test_groups_map_onto_organisations(client):
    one = client.post("/scim/v2/Users", headers=HEADERS,
                      json={"userName": "a@x", "password": "aaaaaa11"}).json()
    two = client.post("/scim/v2/Users", headers=HEADERS,
                      json={"userName": "b@x", "password": "bbbbbb11"}).json()
    group = client.post("/scim/v2/Groups", headers=HEADERS, json={
        "displayName": "Protein Lab", "externalId": "protein-lab",
        "members": [{"value": one["id"]}]})
    assert group.status_code == 201
    body = group.json()
    assert body["displayName"] == "Protein Lab"
    assert [m["value"] for m in body["members"]] == [one["id"]]
    gid = body["id"]

    added = client.patch(f"/scim/v2/Groups/{gid}", headers=HEADERS, json={
        "Operations": [{"op": "add", "path": "members",
                        "value": [{"value": two["id"]}]}]})
    assert added.status_code == 200
    assert len(added.json()["members"]) == 2
    removed = client.patch(f"/scim/v2/Groups/{gid}", headers=HEADERS, json={
        "Operations": [{"op": "remove", "path": "members",
                        "value": [{"value": one["id"]}]}]})
    assert [m["value"] for m in removed.json()["members"]] == [two["id"]]

    listed = client.get("/scim/v2/Groups", headers=HEADERS).json()
    assert listed["totalResults"] == 1
    assert client.delete(f"/scim/v2/Groups/{gid}",
                         headers=HEADERS).status_code == 204
    assert client.get("/scim/v2/Groups", headers=HEADERS).json()[
        "totalResults"] == 0


def test_a_group_that_owns_projects_is_not_deleted(client):
    group = client.post("/scim/v2/Groups", headers=HEADERS, json={
        "displayName": "Busy Lab"}).json()
    add(client.db_path, Project, id="p", org_id=group["id"], slug="p",
        name="P", created_at=0)
    assert client.delete(f"/scim/v2/Groups/{group['id']}",
                         headers=HEADERS).status_code == 409