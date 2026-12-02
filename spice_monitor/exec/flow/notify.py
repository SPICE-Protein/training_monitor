# SPDX-License-Identifier: AGPL-3.0-or-later

"""Outbound alerts for a flow decision.

Alert channels are server-wide: an administrator configures them once in Admin
→ Alert channels, and every notify decision sends one message to every channel.
A flow does not choose a destination. The legacy string form still works for a
direct `send()` call and for channels saved by older versions:

    https://example.org/hook        POST the JSON payload
    slack:https://hooks.slack.com/  Slack incoming webhook, {"text": ...}
    discord:https://discord.com/…   Discord webhook, {"content": ...}
    telegram:<bot token>/<chat id>  Bot API sendMessage

`CHANNELS` is the catalog the Admin page renders, so a new platform is one
entry plus one branch in `_send_channel`. Email needs the SMTP server from
Admin → Email; everything else carries its own URL or token.

Every attempt is recorded in `notifications`, so the alert lane can show what
was sent, when, and what failed. A dead hook never stops a run.
"""
from __future__ import annotations

import asyncio
import copy
import json
import re
import smtplib
import time
import urllib.parse
import urllib.request
import uuid
from email.message import EmailMessage

from sqlalchemy import insert, select

from ...store.models import Notification, Setting

CHANNELS = [
    {
        "name": "webhook", "label": "Webhook",
        "description": "POST the alert JSON to any HTTP endpoint.",
        "fields": [
            {"name": "url", "label": "URL", "required": True,
             "placeholder": "https://example.org/hooks/training"},
            {"name": "headers", "label": "Extra headers", "multiline": True,
             "help": "One Name: value per line, e.g. Authorization: Bearer …"},
        ],
    },
    {
        "name": "email", "label": "Email",
        "description": "Send through the SMTP server configured in Admin → Email.",
        "fields": [
            {"name": "to", "label": "Recipients", "required": True,
             "placeholder": "ops@lab.org, lead@lab.org",
             "help": "Comma-separated; every address gets the alert."},
        ],
    },
    {
        "name": "slack", "label": "Slack",
        "description": "Incoming webhook from a Slack app or workflow.",
        "fields": [
            {"name": "url", "label": "Webhook URL", "required": True,
             "placeholder": "https://hooks.slack.com/services/…"},
        ],
    },
    {
        "name": "discord", "label": "Discord",
        "description": "Channel webhook URL from Discord server settings.",
        "fields": [
            {"name": "url", "label": "Webhook URL", "required": True,
             "placeholder": "https://discord.com/api/webhooks/…"},
        ],
    },
    {
        "name": "teams", "label": "Microsoft Teams",
        "description": "Incoming webhook connector for a channel.",
        "fields": [
            {"name": "url", "label": "Webhook URL", "required": True,
             "placeholder": "https://outlook.office.com/webhook/…"},
        ],
    },
    {
        "name": "telegram", "label": "Telegram",
        "description": "Bot API sendMessage to one chat.",
        "fields": [
            {"name": "token", "label": "Bot token", "required": True,
             "placeholder": "123456:ABC-DEF…"},
            {"name": "chat", "label": "Chat id", "required": True,
             "placeholder": "-1001234567890"},
        ],
    },
    {
        "name": "ntfy", "label": "ntfy",
        "description": "POST the text to an ntfy topic URL.",
        "fields": [
            {"name": "url", "label": "Topic URL", "required": True,
             "placeholder": "https://ntfy.sh/lab-training"},
            {"name": "token", "label": "Access token", "optional": True,
             "help": "Required only when the topic is protected."},
        ],
    },
    {
        "name": "gotify", "label": "Gotify",
        "description": "Create a message with a Gotify application token.",
        "fields": [
            {"name": "url", "label": "Server URL", "required": True,
             "placeholder": "https://gotify.example.org"},
            {"name": "token", "label": "Application token", "required": True,
             "placeholder": "A.cDef…"},
        ],
    },
    {
        "name": "feishu", "label": "Feishu / Lark",
        "description": "Custom bot webhook in a group chat.",
        "fields": [
            {"name": "url", "label": "Webhook URL", "required": True,
             "placeholder": "https://open.feishu.cn/open-apis/bot/v2/hook/…"},
        ],
    },
    {
        "name": "dingtalk", "label": "DingTalk",
        "description": "Custom robot webhook in a group.",
        "fields": [
            {"name": "url", "label": "Webhook URL", "required": True,
             "placeholder": "https://oapi.dingtalk.com/robot/send?access_token=…"},
        ],
    },
    {
        "name": "wecom", "label": "WeCom",
        "description": "Group robot webhook in WeCom (企业微信).",
        "fields": [
            {"name": "url", "label": "Webhook URL", "required": True,
             "placeholder": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…"},
        ],
    },
]

LEGACY_PREFIXES = ("slack", "discord", "telegram", "teams", "ntfy", "gotify",
                   "feishu", "dingtalk", "wecom", "email")
HEADER_NAME = re.compile(r"^[A-Za-z0-9-]+$")


def channels() -> list[dict]:
    """The channel catalog the settings page renders."""
    return copy.deepcopy(CHANNELS)


# ---------------------------------------------------------------- catalog
def _spec(kind: str) -> dict | None:
    return next((item for item in CHANNELS if item["name"] == kind), None)


def normalize_channel(raw: dict, channel_id: str = "") -> dict:
    """Validate one saved channel against its catalog entry.

    Channels are server-wide: an administrator configures them once and every
    notify action fans out to all of them. Required fields are enforced here so
    a half-filled channel cannot make every alert fail at delivery time.
    """
    if not isinstance(raw, dict):
        raise ValueError("a channel must be an object")
    kind = str(raw.get("type") or "").strip().lower()
    spec = _spec(kind)
    if spec is None:
        raise ValueError(f"unknown alert type {kind!r}")
    name = str(raw.get("name") or spec["label"]).strip()[:80] or spec["label"]
    channel = {"id": channel_id or str(raw.get("id") or "") or uuid.uuid4().hex,
               "type": kind, "name": name}
    for field in spec["fields"]:
        value = str(raw.get(field["name"]) or "").strip()
        if field.get("required") and not value:
            raise ValueError(f"{spec['label']}: {field['label']} is required")
        channel[field["name"]] = value
    return channel


async def global_channels(conn) -> list[dict]:
    """Every configured channel, in the order an administrator added them."""
    rows = await _json_setting(conn, "alerts", [])
    if not isinstance(rows, list):
        return []
    out = []
    for row in rows:
        if isinstance(row, dict) and _spec(str(row.get("type") or "").lower()):
            channel = dict(row)
            channel["type"] = str(channel["type"]).lower()
            out.append(channel)
    return out


def channel_label(target) -> str:
    """How a delivery is identified in `notifications.target` and the UI."""
    if not isinstance(target, dict):
        return str(target or "")
    kind = str(target.get("type") or "webhook")
    destination = (target.get("to") or target.get("url")
                   or target.get("chat") or target.get("name") or "")
    return f"{kind}:{destination}"[:300]


def _as_channel(target) -> dict:
    """Turn the legacy string form into the same dict the UI saves."""
    if isinstance(target, dict):
        channel = dict(target)
        channel["type"] = str(channel.get("type") or "webhook").lower()
        return channel
    text = str(target or "").strip()
    if not text:
        raise OSError("empty target")
    head, sep, tail = text.partition(":")
    if sep and head in LEGACY_PREFIXES:
        if head == "telegram":
            token, slash, chat = tail.rpartition("/")
            if not token or not slash:
                raise OSError("telegram target is telegram:<bot token>/<chat id>")
            return {"type": "telegram", "token": token, "chat": chat}
        if head == "gotify":
            url, bar, token = tail.partition("|")
            return {"type": "gotify", "url": url, "token": token if bar else ""}
        if head == "email":
            return {"type": "email", "to": tail}
        return {"type": head, "url": tail}
    if text.startswith(("http://", "https://")):
        return {"type": "webhook", "url": text}
    raise OSError(f"unknown target {text!r}")


# ------------------------------------------------------------------ delivery
def describe(project: str, protein: str, decision: dict, next_ep=None,
             max_ep=None) -> str:
    """One line for an alert. `protein` is the run key, whatever it names."""
    bit = decision.get("decision") or "no decision"
    parts = [f"[{project}] {protein}: {bit}"]
    if next_ep is not None and max_ep is not None:
        parts.append(f"ep {next_ep}/{max_ep}")
    reason = decision.get("reason") or ""
    if reason:
        parts.append(reason)
    return " · ".join(parts)


def _post(url: str, body: bytes, ctype: str, timeout: float,
          headers: dict | None = None) -> None:
    merged = {"Content-Type": ctype}
    merged.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=merged)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if not 200 <= resp.status < 300:
            raise OSError(f"HTTP {resp.status}")


def _extra_headers(raw) -> dict:
    out = {}
    for line in str(raw or "").splitlines():
        name, sep, value = line.partition(":")
        name = name.strip()
        if sep and name and HEADER_NAME.match(name):
            out[name] = value.strip()
    return out


def _subject(text: str) -> str:
    line = str(text or "").splitlines()[0] if text else "Training alert"
    return line[:150]


def _email(smtp: dict, to: str, text: str, timeout: float) -> None:
    host = str((smtp or {}).get("host") or "").strip()
    if not host:
        raise OSError("email is not configured: set SMTP in Admin → Email")
    recipients = [part.strip() for part in
                  str(to or "").replace(";", ",").split(",") if part.strip()]
    if not recipients:
        raise OSError("email alert has no recipients")
    sender = str(smtp.get("sender") or smtp.get("user") or "").strip()
    if not sender:
        raise OSError("SMTP has no sender address: set it in Admin → Email")

    message = EmailMessage()
    message["Subject"] = _subject(text)
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message.set_content(text)

    port = int(smtp.get("port") or 587)
    security = str(smtp.get("security") or "starttls").lower()
    if security == "ssl":
        client = smtplib.SMTP_SSL(host, port, timeout=timeout)
    else:
        client = smtplib.SMTP(host, port, timeout=timeout)
    with client:
        if security == "starttls":
            client.starttls()
        user = str(smtp.get("user") or "")
        if user:
            client.login(user, str(smtp.get("password") or ""))
        client.send_message(message)


def _send_channel(channel: dict, text: str, payload: dict, timeout: float,
                  smtp: dict | None = None) -> None:
    kind = str(channel.get("type") or "webhook").lower()
    url = str(channel.get("url") or "").strip()

    if kind == "email":
        _email(smtp or {}, str(channel.get("to") or ""), text, timeout)
        return
    if not url:
        raise OSError(f"{kind} alert has no URL")
    if kind == "webhook":
        body = json.dumps(dict(payload, text=text)).encode()
        _post(url, body, "application/json", timeout,
              _extra_headers(channel.get("headers")))
        return
    if kind == "slack":
        _post(url, json.dumps({"text": text}).encode(), "application/json",
              timeout)
        return
    if kind == "teams":
        _post(url, json.dumps({"text": text}).encode(), "application/json",
              timeout)
        return
    if kind == "discord":
        _post(url, json.dumps({"content": text}).encode(), "application/json",
              timeout)
        return
    if kind == "telegram":
        token = str(channel.get("token") or "")
        chat = str(channel.get("chat") or "")
        if not token or not chat:
            raise OSError("telegram alert needs a bot token and a chat id")
        query = urllib.parse.urlencode({"chat_id": chat, "text": text})
        _post(f"https://api.telegram.org/bot{token}/sendMessage",
              query.encode(), "application/x-www-form-urlencoded", timeout)
        return
    if kind == "ntfy":
        headers = {"Title": _subject(text)}
        token = str(channel.get("token") or "")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        _post(url, text.encode(), "text/plain; charset=utf-8", timeout, headers)
        return
    if kind == "gotify":
        token = str(channel.get("token") or "")
        if not token:
            raise OSError("gotify alert needs an application token")
        body = json.dumps({"title": _subject(text), "message": text,
                           "priority": 5}).encode()
        _post(url.rstrip("/") + "/message", body, "application/json", timeout,
              {"X-Gotify-Key": token})
        return
    if kind == "feishu":
        body = json.dumps({"msg_type": "text",
                           "content": {"text": text}}).encode()
        _post(url, body, "application/json", timeout)
        return
    if kind in ("dingtalk", "wecom"):
        body = json.dumps({"msgtype": "text",
                           "text": {"content": text}}).encode()
        _post(url, body, "application/json", timeout)
        return
    raise OSError(f"unknown alert type {kind!r}")


def send(target, text: str, payload: dict, timeout: float = 8.0,
         smtp: dict | None = None) -> None:
    """Deliver one alert. Raises OSError with a readable reason on failure."""
    _send_channel(_as_channel(target), text, payload, timeout, smtp)


async def _json_setting(conn, key: str, default):
    try:
        value = (await conn.execute(
            select(Setting.value).where(Setting.key == key))).scalar_one_or_none()
    except Exception:  # noqa: BLE001 - a database from before this table
        return default
    if value is None:
        return default
    try:
        return json.loads(value)
    except ValueError:
        return default


async def smtp_settings(conn) -> dict:
    """The SMTP document, or {} when nothing is configured yet."""
    value = await _json_setting(conn, "smtp", {})
    return value if isinstance(value, dict) else {}


async def deliver(conn, project_id: str, run_id: str | None, targets,
                  text: str, payload: dict, log=print) -> list[dict]:
    """Send one alert per target and record each attempt. Returns the rows.

    Delivery is HTTP or SMTP, so it runs off the event loop; the connection
    itself stays on it, and each attempt is written as its own row.
    """
    out = []
    now = time.time()
    smtp = None
    for target in targets:
        if target is None:
            continue
        channel = _as_channel(target) if isinstance(target, dict) else target
        label = channel_label(target)
        if not label:
            continue
        status, error = "sent", ""
        try:
            if isinstance(channel, dict) and channel.get("type") == "email" \
                    and smtp is None:
                smtp = await smtp_settings(conn)
            await asyncio.to_thread(send, target, text, payload, 8.0, smtp)
        except Exception as exc:  # noqa: BLE001 - a dead channel is not fatal
            status, error = "failed", str(exc)[:500]
            log(f"notify {label} failed: {exc}")
        result = await conn.execute(insert(Notification).values(
            project_id=project_id, run_id=run_id or "", target=label, text=text,
            status=status, error=error, created_at=now))
        out.append({"id": result.lastrowid, "target": label, "status": status,
                    "error": error})
    await conn.commit()
    return out


async def recent(conn, project_id: str, limit: int = 100) -> list[dict]:
    from ...store.db import rows as as_rows
    result = await conn.execute(
        select(Notification.__table__).where(
            Notification.project_id == project_id)
        .order_by(Notification.created_at.desc()).limit(limit))
    return as_rows(result)