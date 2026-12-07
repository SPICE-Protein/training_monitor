# SPDX-License-Identifier: AGPL-3.0-or-later

"""Kaggle logins: OAuth, API tokens and the legacy key file.

`kaggle auth login` is an OAuth 2.0 authorization-code flow with PKCE. The
CLI opens a local browser and catches the callback there, which cannot work
on a server reached from another machine. This module runs the same flow
without the local listener: the browser lands on Kaggle's own redirect page,
which shows the code, and the administrator pastes it back. No `kaggle`
package or CLI is required to sign in.

OAuth credentials are saved in the file `kagglesdk` reads, so the Kaggle CLI
and the Python API agree about the account.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from .accounts import KAGGLE_JSON, KAGGLE_OAUTH, KAGGLE_TOKEN, Prepared

BASE = "https://www.kaggle.com"
# The OAuth service and the token endpoints live on api.kaggle.com. The
# website answers the same paths with an empty HTTP 400, which hides the
# actual reason, so the RPC calls go to the API host the official SDK uses.
API = "https://api.kaggle.com"
RPC = f"{API}/v1"
CLIENT_ID = "kagglesdk"
REDIRECT_URI = f"{BASE}/account/api/oauth/token"
SCOPE = "resources.admin:*"
TOKEN_RE = re.compile(r"KGAT_[0-9a-fA-F]{32}")


def _json(raw: bytes) -> dict:
    try:
        value = json.loads(raw.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _rpc(url: str, body: dict, headers: dict | None = None) -> tuple[int, dict]:
    request = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, _json(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, _json(exc.read() or b"")
    except (urllib.error.URLError, OSError) as exc:
        raise ValueError(f"could not reach Kaggle: {exc}") from exc


def _reason(data: dict, status: int, fallback: str) -> str:
    for key in ("message", "error", "error_description", "detail"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        # The API wraps failures as {"error": {"code", "message", "status"}}.
        if isinstance(value, dict):
            message = value.get("message") or value.get("detail")
            if isinstance(message, str) and message.strip():
                return message.strip()
    return f"{fallback} (HTTP {status})"


def start_login() -> tuple[str, str, str]:
    """Return `(state, code_verifier, authorization_url)`."""
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("utf-8")).digest()).decode("utf-8")
    query = urllib.parse.urlencode({
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPE,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "response_mode": "query",
    })
    return state, verifier, f"{BASE}/api/v1/oauth2/authorize?{query}"


def _save_expiry(creds: dict, seconds) -> None:
    try:
        delay = int(seconds or 0)
    except (TypeError, ValueError):
        delay = 0
    expiry = datetime.now(timezone.utc) + timedelta(seconds=max(0, delay))
    creds["access_token_expiration"] = expiry.isoformat()


def exchange(code: str, verifier: str) -> Prepared:
    """Turn the pasted authorization code into saved credentials."""
    status, data = _rpc(f"{RPC}/security.OAuthService/ExchangeOAuthToken", {
        "code": code.strip(),
        "codeVerifier": verifier,
        "grantType": "authorization_code",
    })
    if status != 200:
        raise ValueError(_reason(data, status, "Kaggle rejected the sign-in code"))
    refresh = str(data.get("refreshToken") or "")
    if not refresh:
        raise ValueError("Kaggle did not return a refresh token; sign in again")
    creds = {
        "refresh_token": refresh,
        "access_token": str(data.get("accessToken") or ""),
        "username": str(data.get("username") or ""),
        "scopes": [SCOPE],
    }
    _save_expiry(creds, data.get("expiresIn"))
    body = json.dumps(creds, indent=2).encode("utf-8")
    return Prepared(kind="oauth", username=creds["username"],
                    files={KAGGLE_OAUTH: body})


def _refresh(creds: dict) -> str:
    refresh = str(creds.get("refresh_token") or "")
    if not refresh:
        raise ValueError("the saved Kaggle login has no refresh token")
    status, data = _rpc(f"{RPC}/users.AccountService/GenerateAccessToken", {
        "refreshToken": refresh,
        "apiVersion": "API_VERSION_V1",
    })
    token = str(data.get("token") or "")
    if status != 200 or not token:
        raise ValueError(_reason(data, status, "could not refresh the Kaggle token"))
    creds["access_token"] = token
    _save_expiry(creds, data.get("expiresIn"))
    if data.get("userName"):
        creds["username"] = str(data["userName"])
    return token


def _expires_soon(creds: dict) -> bool:
    value = str(creds.get("access_token_expiration") or "")
    if not value:
        return True
    try:
        expiry = datetime.fromisoformat(value)
    except ValueError:
        return True
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    return expiry < datetime.now(timezone.utc) + timedelta(minutes=30)


def access_token(config_dir: str, save: bool = True) -> tuple[str, str]:
    """A usable OAuth access token and its username, refreshed if needed."""
    path = os.path.join(config_dir, "credentials.json")
    try:
        with open(path, encoding="utf-8") as stream:
            creds = json.load(stream)
    except (OSError, ValueError) as exc:
        raise ValueError(f"could not read the Kaggle login: {exc}") from exc
    if not isinstance(creds, dict):
        raise ValueError("the saved Kaggle login is not a JSON object")
    token = str(creds.get("access_token") or "")
    if not token or _expires_soon(creds):
        token = _refresh(creds)
        if save:
            try:
                with open(path, "w", encoding="utf-8") as stream:
                    json.dump(creds, stream, indent=2)
                os.chmod(path, 0o600)
            except OSError:
                pass
    return token, str(creds.get("username") or "")


def introspect(token: str) -> str:
    status, data = _rpc(f"{RPC}/security.OAuthService/IntrospectToken",
                        {"token": token},
                        {"Authorization": f"Bearer {token}"})
    if status != 200:
        raise ValueError(_reason(data, status, "Kaggle rejected the token"))
    if not data.get("active"):
        raise ValueError("Kaggle says the token is expired or revoked")
    return str(data.get("username") or "")


def _basic_check(username: str, key: str) -> tuple[bool, str]:
    credential = base64.b64encode(
        f"{username}:{key}".encode("utf-8")).decode("ascii")
    request = urllib.request.Request(
        f"{BASE}/api/v1/kernels/list?page=1&pageSize=1",
        headers={"Authorization": f"Basic {credential}"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return 200 <= response.status < 300, f"HTTP {response.status}"
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return False, "Kaggle rejected the username and key"
        return False, f"Kaggle returned HTTP {exc.code}"
    except (urllib.error.URLError, OSError) as exc:
        return False, f"could not reach Kaggle: {exc}"


def _token(token: str) -> Prepared:
    username = introspect(token)
    return Prepared(kind="token", username=username,
                    files={KAGGLE_TOKEN: (token + "\n").encode("utf-8")})


def prepare_text(text: str, kind: str = "auto") -> Prepared:
    """Parse a pasted token, key file or saved OAuth bundle."""
    text = (text or "").strip()
    if not text:
        raise ValueError("paste a Kaggle token, kaggle.json or credentials file")
    if kind == "auto":
        if "refresh_token" in text:
            kind = "oauth"
        elif TOKEN_RE.search(text):
            kind = "token"
        elif "username" in text and "key" in text:
            kind = "key"
        else:
            raise ValueError(
                "could not tell what was pasted; choose token, kaggle.json "
                "or an OAuth credentials file")

    if kind == "token":
        match = TOKEN_RE.search(text)
        if match is None:
            raise ValueError(
                "a Kaggle API token starts with KGAT_ and has 32 hex "
                "characters; copy the raw token, not the shell assignment")
        return _token(match.group(0))

    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError("the pasted credentials are not valid JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("the pasted credentials must be a JSON object")

    if kind == "key":
        username = str(data.get("username") or "").strip()
        key = str(data.get("key") or "").strip()
        if not username or not key:
            raise ValueError("kaggle.json needs both `username` and `key`")
        # A downloaded file may carry a KGAT_ token in the `key` field.
        if TOKEN_RE.fullmatch(key):
            return _token(key)
        # Rewrite rather than store the paste verbatim: the file is what the
        # Kaggle package reads, and a stray field would be copied along.
        body = json.dumps({"username": username, "key": key},
                          indent=2).encode("utf-8")
        return Prepared(kind="key", username=username,
                        files={KAGGLE_JSON: body})

    if kind == "oauth":
        if not data.get("refresh_token"):
            raise ValueError(
                "this is not a Kaggle OAuth credentials file; it has no "
                "`refresh_token`. Sign in instead, or paste kaggle.json.")
        data.setdefault("scopes", [SCOPE])
        body = json.dumps(data, indent=2).encode("utf-8")
        return Prepared(kind="oauth",
                        username=str(data.get("username") or "").strip(),
                        files={KAGGLE_OAUTH: body})

    raise ValueError(f"unknown Kaggle credential kind {kind!r}")


def check(config_dir: str) -> tuple[bool, str, str]:
    """`(ok, detail, username)` without raising for a bad login."""
    if os.path.isfile(os.path.join(config_dir, "credentials.json")):
        try:
            token, username = access_token(config_dir)
            who = introspect(token) or username
            return True, f"OAuth login is valid ({who or 'unknown user'})", who
        except ValueError as exc:
            return False, str(exc), ""
    token_path = os.path.join(config_dir, "access_token")
    if os.path.isfile(token_path):
        try:
            with open(token_path, encoding="utf-8") as stream:
                token = stream.read().strip()
            if not TOKEN_RE.fullmatch(token):
                return False, "the saved access token is not a KGAT_ token", ""
            return True, "access token is valid", introspect(token)
        except (OSError, ValueError) as exc:
            return False, str(exc), ""
    key_path = os.path.join(config_dir, "kaggle.json")
    if os.path.isfile(key_path):
        try:
            with open(key_path, encoding="utf-8") as stream:
                data = json.load(stream)
        except (OSError, ValueError) as exc:
            return False, f"could not read kaggle.json: {exc}", ""
        username = str(data.get("username") or "")
        key = str(data.get("key") or "")
        if not username or not key:
            return False, "kaggle.json is missing username or key", username
        ok, detail = _basic_check(username, key)
        return ok, ("username and key are valid" if ok else detail), username
    return False, "no Kaggle credentials are stored for this account", ""


def adapter_config(config_dir: str, username: str = "") -> dict:
    """Values for `KaggleApi.config_values` without reading `~/.kaggle`."""
    if os.path.isfile(os.path.join(config_dir, "credentials.json")):
        token, who = access_token(config_dir)
        return {"token": token, "username": who or username, "key": ""}
    token_path = os.path.join(config_dir, "access_token")
    if os.path.isfile(token_path):
        with open(token_path, encoding="utf-8") as stream:
            return {"token": stream.read().strip(), "username": username,
                    "key": ""}
    key_path = os.path.join(config_dir, "kaggle.json")
    with open(key_path, encoding="utf-8") as stream:
        data = json.load(stream)
    return {"username": str(data.get("username") or username),
            "key": str(data.get("key") or ""), "token": ""}
