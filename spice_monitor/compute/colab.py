# SPDX-License-Identifier: AGPL-3.0-or-later

"""Google Colab logins, represented as a browser cookie jar.

Colab has no account API. A runtime is the browser session, so the credential
is the same cookie set Chrome sends to `colab.research.google.com`. The page
is our validation: signed in, the Google bar names the account; signed out,
it links to `ServiceLogin`.

The import accepts the formats people actually have: a Netscape
`cookies.txt`, a Playwright `storage_state.json`, or a Cookie-Editor JSON
export. Only Google-owned cookies are kept, so importing a full browser
export does not copy unrelated sessions onto the server.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

from .accounts import COLAB_STATE, Prepared

COLAB_URL = "https://colab.research.google.com/"
USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/130.0 Safari/537.36")
ACCOUNT_RE = re.compile(
    r'aria-label="Google Account:\s*([^"(]+?)\s*\(([^)]+)\)"')
MAX_COOKIES = 5000


def _google_domain(domain: str) -> bool:
    name = (domain or "").lstrip(".").lower()
    return (name == "google.com" or name.endswith(".google.com")
            or name == "googleusercontent.com"
            or name.endswith(".googleusercontent.com"))


def _cookie(item: dict) -> dict | None:
    name = str(item.get("name") or "").strip()
    domain = str(item.get("domain") or "").strip()
    if not name or not domain or not _google_domain(domain):
        return None
    expires = item.get("expires", item.get("expirationDate", -1))
    try:
        expires = float(expires)
    except (TypeError, ValueError):
        expires = -1
    if expires == 0:
        expires = -1  # Netscape uses 0 for a session cookie.
    cookie = {
        "name": name,
        "value": str(item.get("value") or ""),
        "domain": domain,
        "path": str(item.get("path") or "/"),
        "secure": bool(item.get("secure", True)),
        "httpOnly": bool(item.get("httpOnly", False)),
        "expires": expires,
    }
    same_site = str(item.get("sameSite") or "").lower().replace("_", "")
    if same_site in ("strict", "lax", "none", "norestriction"):
        cookie["sameSite"] = {
            "strict": "Strict", "lax": "Lax", "none": "None",
            "norestriction": "None",
        }[same_site]
    return cookie


def _netscape(text: str) -> list[dict]:
    cookies = []
    for line in text.splitlines():
        line = line.strip()
        http_only = line.startswith("#HttpOnly_")
        if http_only:
            line = line[len("#HttpOnly_"):]
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _flag, path, secure, expires, name, value = parts[:7]
        cookies.append(_cookie({
            "domain": domain, "path": path,
            "secure": secure.strip().upper() == "TRUE",
            "expires": expires, "name": name, "value": value,
            "httpOnly": http_only,
        }))
    return [cookie for cookie in cookies if cookie]


def _json_cookies(text: str) -> tuple[list[dict], list]:
    data = json.loads(text)
    origins: list = []
    if isinstance(data, dict):
        items = data.get("cookies") or []
        origins = data.get("origins") or []
    elif isinstance(data, list):
        items = data
    else:
        raise ValueError("the cookie file must be a JSON object or array")
    if not isinstance(items, list):
        raise ValueError("`cookies` in the file is not a list")
    cookies = [_cookie(item) for item in items if isinstance(item, dict)]
    return [cookie for cookie in cookies if cookie], origins


def parse(text: str) -> tuple[list[dict], list]:
    """Normalize a cookie export to Playwright cookies and origins."""
    text = (text or "").strip()
    if not text:
        raise ValueError("paste a cookies.txt or storage_state.json file")
    if len(text) > 4 << 20:
        raise ValueError("the cookie file is larger than 4 MiB")
    if text[:1] in ("{", "["):
        cookies, origins = _json_cookies(text)
    else:
        cookies, origins = _netscape(text), []
    if not cookies:
        raise ValueError(
            "no Google cookies were found; export from a browser signed in "
            "to colab.research.google.com and include google.com cookies")
    if len(cookies) > MAX_COOKIES:
        raise ValueError(f"the export has more than {MAX_COOKIES} Google cookies")
    return cookies, origins


def prepare_text(text: str) -> Prepared:
    cookies, origins = parse(text)
    state = {"cookies": cookies, "origins": origins}
    body = json.dumps(state, indent=2).encode("utf-8")
    return Prepared(kind="cookies", files={COLAB_STATE: body})


def _matches(domain: str, host: str) -> bool:
    name = domain.lstrip(".").lower()
    return host == name or host.endswith("." + name)


def _cookie_header(cookies: list[dict]) -> str:
    pairs = [f"{cookie['name']}={cookie['value']}" for cookie in cookies
             if _matches(cookie.get("domain", ""),
                         "colab.research.google.com")]
    return "; ".join(pairs)


def check(state_path: str) -> tuple[bool, str, str]:
    """`(ok, detail, email)` after asking Colab who the cookies belong to."""
    try:
        with open(state_path, encoding="utf-8") as stream:
            state = json.load(stream)
        cookies = state.get("cookies") or []
    except (OSError, ValueError) as exc:
        return False, f"could not read the saved cookies: {exc}", ""
    header = _cookie_header(cookies)
    if not header:
        return False, "the saved file has no cookies for colab.research.google.com", ""
    request = urllib.request.Request(COLAB_URL, headers={
        "Cookie": header,
        "User-Agent": USER_AGENT,
        "Accept-Language": "en-US,en;q=0.9",
    })
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            final = response.geturl()
            body = response.read(2 << 20).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return False, "Google refused the cookies; sign in again", ""
        return False, f"Colab returned HTTP {exc.code}", ""
    except (urllib.error.URLError, OSError) as exc:
        return False, f"could not reach Colab: {exc}", ""
    if "accounts.google.com" in final:
        return False, "Google redirected to sign-in; the cookies are not signed in", ""
    named = ACCOUNT_RE.search(body)
    if named:
        email = named.group(2).strip()
        return True, f"signed in as {named.group(1).strip()} ({email})", email
    if 'aria-label="Sign in"' in body or "ServiceLogin?passive=true" in body:
        return False, "the cookies are signed out or expired", ""
    # Colab served the app, so the session reached it; the profile menu may
    # be rendered by script, in which case the email is simply unknown.
    return True, "Colab accepted the cookies", ""
