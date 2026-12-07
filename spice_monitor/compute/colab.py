# SPDX-License-Identifier: AGPL-3.0-or-later

"""Google Colab accounts: OAuth credentials for the official Colab API.

Colab's public API (`colaboratory.googleapis.com`) creates and deletes
runtime assignments for a signed-in person, so the credential is a Google
OAuth refresh token with the `colaboratory` scope, plus a Google Cloud
project that has the API enabled. The project is sent as
`x-goog-user-project`; user credentials are refused without it.

The sign-in uses the public installed-app client shipped in the official
Colab CLI (project `colab-cli`) with a loopback redirect. The monitor opens
a one-shot listener on `127.0.0.1`, so a browser on the same host completes
the sign-in and the page finishes on its own; when the listener is not
reachable (a remote browser or a container port), the address bar still
holds the code and it can be pasted. The official CLI's remote copy-paste
redirect now answers `redirect_uri_mismatch` for this client, so it is not
used here. A pasted Application Default Credentials file works too, and is
the headless path.

The API is the credential check: `runtimespecs` says which accelerators the
account may create, and `subscription` says whether it is the free tier.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

from .accounts import COLAB_CREDENTIALS, Prepared

# Public installed-app client used by the Google Cloud SDK and the official
# Colab CLI. Its loopback redirect accepts any port, which is what the
# sign-in below relies on.
CLIENT_ID = ("764086051850-6qr4p6gpi6hn506pt8ejuq83di341hur"
             ".apps.googleusercontent.com")
CLIENT_SECRET = "d-FL95Q19q7MQmFpd7hHD0Ty"
AUTH_URL = "https://accounts.google.com/o/oauth2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
API = "https://colaboratory.googleapis.com"
LOGIN_TTL = 10 * 60

SCOPES = [
    "openid",
    "email",
    "profile",
    "https://www.googleapis.com/auth/colaboratory",
]


def _json(raw: bytes) -> dict:
    try:
        value = json.loads(raw.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _error(data: dict, status: int, fallback: str) -> str:
    error = data.get("error")
    if isinstance(error, dict):
        message = str(error.get("message") or error.get("status") or "")
        if message:
            return message
    if isinstance(error, str):
        description = str(data.get("error_description") or "")
        return f"{error}: {description}" if description else error
    return f"{fallback} (HTTP {status})"


def _post_form(fields: dict) -> tuple[int, dict]:
    request = urllib.request.Request(
        TOKEN_URL, data=urllib.parse.urlencode(fields).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, _json(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, _json(exc.read() or b"")
    except (urllib.error.URLError, OSError) as exc:
        raise ValueError(f"could not reach Google: {exc}") from exc


def _get(url: str, headers: dict) -> tuple[int, dict]:
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, _json(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, _json(exc.read() or b"")
    except (urllib.error.URLError, OSError) as exc:
        raise ValueError(f"could not reach Google: {exc}") from exc


class _Callback:
    def __init__(self, state: str) -> None:
        self.state = state
        self.code = ""
        self.error = ""
        # Set by `take_code` when the API has consumed the code; the listener
        # then closes instead of waiting out its timeout.
        self.release = threading.Event()
        self.server: HTTPServer | None = None


_CALLBACKS: dict[str, _Callback] = {}
_CALLBACK_LOCK = threading.Lock()


class _CallbackHandler(BaseHTTPRequestHandler):
    callback: _Callback

    def _page(self, status: int, message: str) -> None:
        body = ("<!doctype html><meta charset='utf-8'><title>SPICE Monitor"
                "</title><body style='font:16px system-ui;margin:4rem auto;"
                "max-width:32rem;text-align:center'><p>"
                f"{message}</p></body>").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler contract
        params = urllib.parse.parse_qs(
            urllib.parse.urlparse(self.path).query)
        if params.get("state", [""])[0] != self.callback.state:
            self._page(400, "This sign-in link belongs to another request.")
            return
        error = params.get("error", [""])[0]
        if error:
            self.callback.error = (
                params.get("error_description", [error])[0] or error)
            self._page(400, f"Google refused the sign-in: {error}")
        else:
            self.callback.code = params.get("code", [""])[0]
            self._page(200, "Signed in. You can close this tab and return "
                            "to SPICE Monitor.")

    def log_message(self, fmt: str, *args) -> None:
        return


def _listen(state: str) -> tuple[_Callback, int]:
    """Bind a one-shot listener and return its callback and port."""
    callback = _Callback(state)
    handler = type("_Handler", (_CallbackHandler,), {"callback": callback})
    server = HTTPServer(("127.0.0.1", 0), handler)
    callback.server = server
    with _CALLBACK_LOCK:
        _CALLBACKS[state] = callback
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def expire() -> None:
        # The callback may arrive long before the UI polls; only closing the
        # login or the timeout may remove the captured code.
        callback.release.wait(LOGIN_TTL)
        with _CALLBACK_LOCK:
            _CALLBACKS.pop(state, None)
        try:
            server.shutdown()
        finally:
            server.server_close()

    threading.Thread(target=expire, daemon=True).start()
    return callback, server.server_address[1]


def start_login() -> tuple[str, str, str, str]:
    """Return `(state, verifier, redirect_uri, authorization_url)`.

    The verifier protects the code exchange (PKCE). The listener lives until
    the API consumes the code or the login expires; nothing is created when
    the user closes the tab.
    """
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    try:
        _, port = _listen(state)
    except OSError as exc:
        raise ValueError(
            "could not open a local sign-in listener; use the ADC file "
            "instead") from exc
    redirect_uri = f"http://127.0.0.1:{port}/"
    query = urllib.parse.urlencode({
        "client_id": CLIENT_ID,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    return state, verifier, redirect_uri, f"{AUTH_URL}?{query}"


def callback_status(state: str) -> dict:
    """What the browser listener has seen: pending, ready, error or manual."""
    with _CALLBACK_LOCK:
        callback = _CALLBACKS.get(state)
    if callback is None:
        return {"status": "manual"}
    if callback.error:
        return {"status": "error", "detail": callback.error}
    if callback.code:
        return {"status": "ready"}
    return {"status": "pending"}


def _close(state: str) -> _Callback | None:
    with _CALLBACK_LOCK:
        callback = _CALLBACKS.pop(state, None)
    if callback is not None:
        callback.release.set()
        if callback.server is not None:
            threading.Thread(target=callback.server.shutdown,
                             daemon=True).start()
    return callback


def take_code(state: str) -> str:
    """The code the listener captured, consumed by the finish endpoint."""
    callback = _close(state)
    return callback.code if callback is not None else ""


def drop_login(state: str) -> None:
    """Close a listener without consuming it, e.g. a pasted code wins."""
    _close(state)


def _userinfo(token: str) -> str:
    status, data = _get(USERINFO_URL, {"Authorization": f"Bearer {token}"})
    if status != 200:
        return ""
    return str(data.get("email") or "")


def _refresh(creds: dict) -> str:
    refresh = str(creds.get("refresh_token") or "")
    if not refresh:
        raise ValueError("this Colab account has no refresh token")
    status, data = _post_form({
        "client_id": creds.get("client_id") or CLIENT_ID,
        "client_secret": creds.get("client_secret") or CLIENT_SECRET,
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    })
    token = str(data.get("access_token") or "")
    if status != 200 or not token:
        raise ValueError(_error(data, status,
                                "Google rejected the Colab refresh token"))
    creds["access_token"] = token
    try:
        expires = int(data.get("expires_in") or 0)
    except (TypeError, ValueError):
        expires = 0
    creds["access_token_expiry"] = (
        datetime.now(timezone.utc).timestamp() + max(0, expires))
    return token


def access_token(creds: dict) -> str:
    """A usable access token, refreshed when it is missing or near expiry."""
    token = str(creds.get("access_token") or "")
    try:
        expiry = float(creds.get("access_token_expiry") or 0)
    except (TypeError, ValueError):
        expiry = 0
    if token and expiry > time.time() + 60:
        return token
    return _refresh(creds)


def _save(path: str, creds: dict) -> None:
    """Persist a refreshed access token beside its refresh token."""
    body = json.dumps(creds, indent=2).encode("utf-8")
    handle, temp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".colab-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(body)
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except BaseException:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise


class CapacityError(ValueError):
    """Colab refused the assignment for a reason that may pass later."""


class NotFound(ValueError):
    """The runtime no longer exists."""


def _error_message(data: dict, status: int, fallback: str) -> str:
    message = _error(data, status, fallback)
    lowered = message.lower()
    if ("disabled" in lowered or "not been used" in lowered
            or "service_disabled" in lowered):
        message += (" — enable the Colab API for this project at "
                    "console.cloud.google.com/apis/library/"
                    "colaboratory.googleapis.com")
    return message


def _request(creds: dict, method: str, path: str, body: dict | None = None,
             query: dict | None = None,
             timeout: int = 120) -> tuple[int, dict]:
    """One call against the Colab API with a fresh access token.

    The token may be refreshed into `creds`; the caller persists it so a
    later process does not refresh the same token again.
    """
    token = access_token(creds)
    quota = str(creds.get("quota_project") or "").strip()
    if not quota:
        raise ValueError("this Colab account has no quota project")
    url = f"{API}{path}"
    if query:
        url += "?" + urllib.parse.urlencode(query)
    headers = {
        "Authorization": f"Bearer {token}",
        "x-goog-user-project": quota,
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers,
                                     method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, _json(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, _json(exc.read() or b"")
    except (urllib.error.URLError, OSError) as exc:
        raise CapacityError(f"could not reach the Colab API: {exc}") from exc


def _call(creds: dict, method: str, path: str, body: dict | None = None,
          query: dict | None = None, timeout: int = 120,
          missing_ok: bool = False) -> dict:
    status, data = _request(creds, method, path, body, query, timeout)
    if status in (200, 201, 204):
        return data
    if status == 404 and missing_ok:
        return {}
    message = _error_message(data, status, f"Colab API returned HTTP {status}")
    if status == 404:
        raise NotFound(message)
    if status in (408, 409, 429) or status >= 500:
        raise CapacityError(message)
    raise ValueError(message)


_TIERS = {
    "SUBSCRIPTION_TIER_FREE": "free",
    "SUBSCRIPTION_TIER_PRO": "Pro",
    "SUBSCRIPTION_TIER_PRO_PLUS": "Pro+",
}


def _detail(creds: dict) -> str:
    subscription = _call(creds, "GET", "/v1beta/subscription")
    tier = _TIERS.get(str(subscription.get("tier") or ""), "unknown")
    specs = _call(creds, "GET", "/v1beta/runtimespecs")
    names = sorted({spec_name(item.get("key") or {})
                    for item in specs.get("runtimeSpecs") or []
                    if isinstance(item, dict) and item.get("eligible")})
    eligible = ", ".join(names) if names else "no eligible runtimes"
    return f"{tier} tier · eligible: {eligible}"


def spec_name(key: dict) -> str:
    accelerator = str(key.get("accelerator") or "")
    variant = str(key.get("variant") or "")
    if variant == "VARIANT_CPU" or accelerator == "NONE":
        return "CPU"
    if variant == "VARIANT_TPU":
        return f"TPU {accelerator.lower()}"
    return accelerator or variant


# --------------------------------------------------------------- runtimes
def eligible_specs(creds: dict) -> list[dict]:
    """The runtime specs this account may create, as the API reports them."""
    out = _call(creds, "GET", "/v1beta/runtimespecs")
    return [item["key"] for item in out.get("runtimeSpecs") or []
            if isinstance(item, dict) and item.get("eligible")
            and isinstance(item.get("key"), dict)]


def list_runtimes(creds: dict) -> list[dict]:
    out = _call(creds, "GET", "/v1beta/runtimes")
    return [item for item in out.get("runtimes") or []
            if isinstance(item, dict)]


def get_runtime(creds: dict, name: str) -> dict | None:
    data = _call(creds, "GET", f"/v1beta/{name}", missing_ok=True)
    return data or None


def delete_runtime(creds: dict, name: str) -> None:
    _call(creds, "DELETE", f"/v1beta/{name}",
          query={"allowMissing": "true"}, missing_ok=True)


def create_runtime(creds: dict, spec: dict,
                   runtime_id: str = "") -> tuple[str, dict]:
    """Create a runtime; return `(operation_name, runtime)`.

    One of the two is empty: the service normally returns an operation to
    poll, but a fast success may carry the runtime directly.
    """
    query = {"runtimeId": runtime_id} if runtime_id else None
    out = _call(creds, "POST", "/v1beta/runtimes",
                body={"runtimeSpec": spec}, query=query)
    name = str(out.get("name") or "")
    if out.get("done"):
        error = out.get("error")
        if error:
            raise _operation_error(error)
        return "", (out.get("response") or {})
    if not name:
        raise CapacityError("the Colab API did not return an operation")
    return name, {}


def _operation_error(error: dict) -> ValueError:
    code = error.get("code")
    message = str(error.get("message") or error.get("status") or
                  "the runtime operation failed")
    if code in (8, 9, 14, 429) or any(
            word in message.lower() for word in
            ("capacity", "resource", "unavailable", "quota", "try again")):
        return CapacityError(message)
    return ValueError(message)


def wait_operation(creds: dict, name: str, timeout: float = 300,
                   interval: float = 3) -> dict:
    """Poll an operation until it is done and return its runtime."""
    deadline = time.time() + max(1.0, timeout)
    while True:
        operation = _call(creds, "GET", f"/v1/{name}")
        if operation.get("done"):
            error = operation.get("error")
            if error:
                raise _operation_error(error)
            return operation.get("response") or {}
        if time.time() >= deadline:
            raise CapacityError(
                f"the runtime assignment did not finish within {timeout:g}s")
        time.sleep(interval)


_RUNTIME_ID = "spice-"


def _new_runtime_id() -> str:
    # RFC-1034: lowercase, starts with a letter, ends alphanumeric.
    return _RUNTIME_ID + secrets.token_hex(10)


def _runtime_by_id(creds: dict, runtime_id: str) -> dict | None:
    for runtime in list_runtimes(creds):
        if str(runtime.get("name") or "").endswith("/" + runtime_id):
            return runtime
    return None


# Accelerators this module prefers when the project says "auto". Free-tier
# accounts only receive T4 (and CPU) from runtimespecs, so the order matters
# mostly for paid accounts that may also see L4 or A100.
_ACCELERATOR_RANK = {
    "H100": 0, "A100": 1, "L4": 2, "G4": 3, "T4": 4,
    "V5E1": 5, "V6E1": 5, "NONE": 9,
}


def _rank_spec(spec: dict) -> tuple:
    accelerator = str(spec.get("accelerator") or "").upper()
    variant = str(spec.get("variant") or "")
    if variant == "VARIANT_CPU":
        accelerator = "NONE"
    return (_ACCELERATOR_RANK.get(accelerator, 6),
            str(spec.get("shape") or "") != "SHAPE_STANDARD",
            accelerator)


def _choose_specs(specs: list[dict], accelerator: str,
                  shape: str = "") -> list[dict]:
    wanted = (accelerator or "auto").strip().upper()
    shape_wanted = (shape or "").strip().upper()
    if shape_wanted in ("STANDARD", "HIGHMEM"):
        shape_wanted = f"SHAPE_{shape_wanted}"
    out = []
    for spec in specs:
        acc = str(spec.get("accelerator") or "").upper()
        variant = str(spec.get("variant") or "")
        name = "CPU" if variant == "VARIANT_CPU" or acc == "NONE" else acc
        if wanted != "AUTO":
            if wanted == "CPU" and name != "CPU":
                continue
            if wanted == "TPU" and variant != "VARIANT_TPU":
                continue
            if wanted not in ("CPU", "TPU") and name != wanted:
                continue
        elif name == "CPU" or variant == "VARIANT_TPU":
            # "auto" is the free-GPU path; CPU and TPU only on request.
            continue
        if shape_wanted and str(spec.get("shape") or "") != shape_wanted:
            continue
        out.append(spec)
    out.sort(key=_rank_spec)
    return out


def grab(creds: dict, accelerator: str = "auto", shape: str = "",
         timeout: float = 900, log=None) -> dict:
    """Assign a runtime, retrying while Colab has no capacity.

    `runtimespecs` already filters to what this account may use, so a free
    account only ever sees T4 and CPU. Each round tries every acceptable
    spec once; a failed operation is usually a transient shortage and the
    next round starts after a growing pause.
    """
    specs = eligible_specs(creds)
    chosen = _choose_specs(specs, accelerator, shape)
    if not chosen:
        names = ", ".join(sorted({spec_name(item) for item in specs})) \
            or "none"
        raise ValueError(
            f"{accelerator or 'auto'} is not available to this account "
            f"(eligible: {names})")
    deadline = time.time() + max(0.0, timeout)
    pause = 5.0
    round_number = 0
    while True:
        round_number += 1
        for spec in chosen:
            runtime_id = _new_runtime_id()
            try:
                operation, runtime = create_runtime(creds, spec, runtime_id)
                if runtime:
                    return runtime
                runtime = wait_operation(creds, operation,
                                         timeout=min(300, max(
                                             30, deadline - time.time())))
                return runtime
            except CapacityError as exc:
                if log:
                    log(f"colab {spec_name(spec)}: {exc}")
                found = _runtime_by_id(creds, runtime_id)
                if found is not None:
                    return found
        if time.time() >= deadline:
            raise CapacityError(
                "Colab did not assign a runtime before the grab timeout; "
                "the flow will retry the session")
        if log:
            log(f"colab: no capacity yet, retrying in {pause:.0f}s")
        time.sleep(pause)
        pause = min(60.0, pause * 2)
        if round_number >= 60:
            raise CapacityError("Colab capacity retry loop exceeded its bound")


def exchange(code: str, quota_project: str, verifier: str = "",
             redirect_uri: str = "") -> Prepared:
    """Exchange the code and save the account's refresh token."""
    quota_project = (quota_project or "").strip()
    if not quota_project:
        raise ValueError(
            "a Google Cloud project with the Colab API enabled is required; "
            "enter its project id")
    fields = {
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "code": code.strip(),
        "grant_type": "authorization_code",
    }
    if redirect_uri:
        fields["redirect_uri"] = redirect_uri
    if verifier:
        fields["code_verifier"] = verifier
    status, data = _post_form(fields)
    if status != 200:
        raise ValueError(_error(data, status,
                                "Google rejected the sign-in code"))
    refresh = str(data.get("refresh_token") or "")
    if not refresh:
        raise ValueError(
            "Google did not return a refresh token; sign in again and keep "
            "the consent prompt")
    creds = {
        "method": "oauth",
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "refresh_token": refresh,
        "scopes": str(data.get("scope") or "").split() or SCOPES,
        "quota_project": quota_project,
        "access_token": str(data.get("access_token") or ""),
    }
    try:
        creds["access_token_expiry"] = (
            datetime.now(timezone.utc).timestamp()
            + int(data.get("expires_in") or 0))
    except (TypeError, ValueError):
        creds["access_token_expiry"] = 0
    email = _userinfo(creds["access_token"]) if creds["access_token"] else ""
    creds["email"] = email
    return Prepared(kind="oauth", username=email,
                    files={COLAB_CREDENTIALS:
                           json.dumps(creds, indent=2).encode("utf-8")})


def prepare_text(text: str, quota_project: str = "") -> Prepared:
    """Normalize a pasted ADC file or google-auth credentials JSON."""
    text = (text or "").strip()
    if not text:
        raise ValueError("paste an Application Default Credentials JSON file")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError("the pasted credentials are not valid JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("the pasted credentials must be a JSON object")
    if data.get("type") == "service_account":
        raise ValueError(
            "a service account cannot create Colab runtimes; Colab assigns "
            "them to a person, so use an OAuth login or a user ADC file")
    refresh = str(data.get("refresh_token") or "")
    if not refresh:
        raise ValueError("the pasted credentials have no `refresh_token`")
    quota = (quota_project or data.get("quota_project_id")
             or data.get("quota_project") or "").strip()
    if not quota:
        raise ValueError(
            "enter the Google Cloud project id; the Colab API refuses user "
            "credentials without a quota project")
    method = "adc" if data.get("type") == "authorized_user" else "oauth"
    creds = {
        "method": method,
        "client_id": str(data.get("client_id") or CLIENT_ID),
        "client_secret": str(data.get("client_secret") or CLIENT_SECRET),
        "refresh_token": refresh,
        "scopes": data.get("scopes") or SCOPES,
        "quota_project": quota,
        "email": str(data.get("email") or ""),
    }
    return Prepared(kind=method, username=creds["email"],
                    files={COLAB_CREDENTIALS:
                           json.dumps(creds, indent=2).encode("utf-8")})


def load_credentials(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as stream:
            creds = json.load(stream)
    except (OSError, ValueError) as exc:
        raise ValueError(f"could not read the Colab credentials: {exc}") from exc
    if not isinstance(creds, dict) or not creds.get("refresh_token"):
        raise ValueError("the Colab credentials have no refresh token")
    return creds


def save_credentials(path: str, creds: dict) -> None:
    """Persist a refreshed access token; the file is already private."""
    try:
        _save(path, creds)
    except OSError:
        # A read-only account directory only costs one refresh per call.
        pass


def check(credentials_path: str) -> tuple[bool, str, str]:
    """Refresh the token and ask the Colab API who and what it can create."""
    try:
        with open(credentials_path, encoding="utf-8") as stream:
            creds = json.load(stream)
        if not isinstance(creds, dict):
            raise ValueError("not a JSON object")
    except (OSError, ValueError) as exc:
        return False, f"could not read the Colab credentials: {exc}", ""
    try:
        token = access_token(creds)
    except ValueError as exc:
        return False, str(exc), ""
    try:
        _save(credentials_path, creds)
    except OSError:
        # A read-only credential directory must not turn a valid token into a
        # failed check; the next check simply refreshes again.
        pass
    email = _userinfo(token) or str(creds.get("email") or "")
    quota = str(creds.get("quota_project") or "")
    if not quota:
        return False, "the account has no quota project", email
    try:
        return True, _detail(creds), email
    except ValueError as exc:
        return False, str(exc), email
