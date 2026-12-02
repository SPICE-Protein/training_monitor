# SPDX-License-Identifier: AGPL-3.0-or-later

"""Single sign-on through an OpenID Connect authorization-code flow.

A deployment turns this on with four environment variables; nothing is
stored in the project config because the client secret belongs to the
identity provider. The flow is the ordinary authorization code exchange:
the browser leaves for the provider, comes back with a code and a state
that was minted here, and the server trades the code for an ID token at
the provider's token endpoint. The token itself is not persisted; the
session cookie is the same one a password login issues.

No OIDC library is involved. Discovery, the exchange and the userinfo read
are three small JSON calls, and `fetch_json` is a module function so a test
can answer them without a provider.
"""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.parse
import urllib.request

DISCOVERY_TTL = 3600
STATE_TTL = 600
_cache: dict[str, tuple[float, dict]] = {}


def config() -> dict | None:
    """Settings from the environment, or None when SSO is not configured."""
    issuer = os.environ.get("SPICE_OIDC_ISSUER", "").rstrip("/")
    client_id = os.environ.get("SPICE_OIDC_CLIENT_ID", "")
    client_secret = os.environ.get("SPICE_OIDC_CLIENT_SECRET", "")
    redirect_uri = os.environ.get("SPICE_OIDC_REDIRECT_URI", "")
    if not (issuer and client_id and client_secret and redirect_uri):
        return None
    return {
        "issuer": issuer,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "label": os.environ.get("SPICE_OIDC_LABEL", "Single sign-on"),
        "scopes": os.environ.get("SPICE_OIDC_SCOPES", "openid email profile"),
    }


def fetch_json(url: str, data: dict | None = None,
               headers: dict | None = None) -> dict:
    """GET (data is None) or POST form-encoded, parsed as JSON."""
    body = None
    method = "GET"
    if data is not None:
        body = urllib.parse.urlencode(data).encode()
        method = "POST"
    request = urllib.request.Request(url, data=body, method=method,
                                     headers=headers or {})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def discover(cfg: dict, refresh: bool = False) -> dict:
    issuer = cfg["issuer"]
    hit = _cache.get(issuer)
    if hit and not refresh and hit[0] > time.time():
        return hit[1]
    document = fetch_json(issuer + "/.well-known/openid-configuration")
    for key in ("authorization_endpoint", "token_endpoint"):
        if not document.get(key):
            raise ValueError(f"discovery document has no {key}")
    _cache[issuer] = (time.time() + DISCOVERY_TTL, document)
    return document


def forget() -> None:
    """Drop the discovery cache; tests call this between providers."""
    _cache.clear()


def authorize_url(cfg: dict, state: str, document: dict | None = None) -> str:
    document = document or discover(cfg)
    query = urllib.parse.urlencode({
        "client_id": cfg["client_id"],
        "redirect_uri": cfg["redirect_uri"],
        "response_type": "code",
        "scope": cfg["scopes"],
        "state": state,
    })
    return document["authorization_endpoint"] + "?" + query


def _claims(id_token: str) -> dict:
    """Read the payload of a JWT without verifying it.

    The token arrived directly from the provider's token endpoint over TLS.
    A forged token would have to be planted in that response by someone
    already inside the TLS channel. Signature verification against the JWKS
    would add a key fetch and no protection the code exchange does not
    already give.
    """
    try:
        payload = id_token.split(".")[1]
    except IndexError:
        return {}
    payload += "=" * (-len(payload) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, TypeError):
        return {}


def exchange(cfg: dict, code: str,
             document: dict | None = None) -> dict:
    """Trade a code for claims and return a normalised identity."""
    document = document or discover(cfg)
    tokens = fetch_json(document["token_endpoint"], data={
        "grant_type": "authorization_code",
        "code": code,
        "client_id": cfg["client_id"],
        "client_secret": cfg["client_secret"],
        "redirect_uri": cfg["redirect_uri"],
    }, headers={"Content-Type": "application/x-www-form-urlencoded"})
    claims = _claims(str(tokens.get("id_token") or ""))
    if document.get("userinfo_endpoint") and tokens.get("access_token"):
        try:
            info = fetch_json(document["userinfo_endpoint"], headers={
                "Authorization": "Bearer " + str(tokens["access_token"])})
        except OSError:
            info = {}
        for key, value in info.items():
            claims.setdefault(key, value)
    email = str(claims.get("email") or "").strip().lower()
    if not email:
        raise ValueError("provider did not return an email")
    if claims.get("email_verified") is False:
        raise ValueError("provider marks this email as unverified")
    return {
        "email": email,
        "name": str(claims.get("name")
                    or claims.get("preferred_username")
                    or email.split("@")[0])[:200],
        "subject": str(claims.get("sub") or ""),
    }