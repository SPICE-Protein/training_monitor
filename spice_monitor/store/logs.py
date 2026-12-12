# SPDX-License-Identifier: AGPL-3.0-or-later

"""Append-only per-run console log storage.

Logs are stored as JSONL files alongside the SQLite database rather than
inside it so high-frequency stdout/stderr streaming never contends with
metric or heartbeat transactions.
"""
from __future__ import annotations

import json
import os
import time


def _safe_id(run_id: str) -> str:
    cleaned = "".join(ch for ch in str(run_id) if ch.isalnum() or ch in "-_")
    if not cleaned:
        raise ValueError("invalid run_id")
    return cleaned


def log_path(db_path: str, run_id: str) -> str:
    root = os.path.dirname(os.path.abspath(db_path))
    return os.path.join(root, "logs", f"{_safe_id(run_id)}.jsonl")


def _last_seq(path: str) -> int:
    if not os.path.isfile(path):
        return 0
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            if size == 0:
                return 0
            offset = max(0, size - 8192)
            handle.seek(offset)
            tail = handle.read().decode("utf-8", errors="replace").splitlines()
        for raw in reversed(tail):
            raw = raw.strip()
            if not raw:
                continue
            try:
                return int(json.loads(raw).get("seq") or 0)
            except (ValueError, TypeError):
                continue
    except OSError:
        return 0
    return 0


def append(db_path: str, run_id: str, lines: list[dict]) -> int:
    """Append new log records, skipping any `seq` already persisted."""
    if not lines:
        return 0
    path = log_path(db_path, run_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    last = _last_seq(path)
    now = time.time()
    written = 0
    with open(path, "a", encoding="utf-8") as handle:
        for item in lines:
            seq = int(item.get("seq") or 0)
            if seq > 0 and seq <= last:
                continue
            if seq <= 0:
                last += 1
                seq = last
            else:
                last = seq
            record = {
                "seq": seq,
                "ts": float(item.get("ts") or now),
                "stream": str(item.get("stream") or "stdout"),
                "level": str(item.get("level") or "INFO"),
                "msg": str(item.get("msg") or ""),
            }
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            written += 1
    return written


def read(db_path: str, run_id: str, *, after_seq: int = 0, limit: int = 500,
         stream: str = "", query: str = "") -> dict:
    """Read log lines for `run_id`, optionally filtered and tailed."""
    path = log_path(db_path, run_id)
    if not os.path.isfile(path):
        return {"lines": [], "next_seq": after_seq}
    limit = max(1, min(int(limit), 5000))
    needle = query.strip().lower()
    stream_filter = stream.strip().lower()
    matched: list[dict] = []
    next_seq = int(after_seq)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    item = json.loads(raw)
                except ValueError:
                    continue
                seq = int(item.get("seq") or 0)
                if seq > next_seq:
                    next_seq = seq
                if seq <= after_seq:
                    continue
                if stream_filter and str(item.get("stream") or "").lower() != stream_filter:
                    continue
                if needle and needle not in str(item.get("msg") or "").lower():
                    continue
                matched.append(item)
    except OSError:
        return {"lines": [], "next_seq": after_seq}
    if after_seq == 0 and len(matched) > limit:
        matched = matched[-limit:]
    elif len(matched) > limit:
        matched = matched[:limit]
        next_seq = int(matched[-1].get("seq") or next_seq)
    return {"lines": matched, "next_seq": next_seq}
