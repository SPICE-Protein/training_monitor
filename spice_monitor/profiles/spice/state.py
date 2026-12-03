# SPDX-License-Identifier: AGPL-3.0-or-later

"""The SPICE lineage state: one directory merged back after each session.

`merge_harvest` refuses an output whose `next_episode` is not ahead of the
state already on disk. A kernel that mounted a stale dataset version can
finish later and hand back an older checkpoint; letting that through would
rewind the lineage.
"""
from __future__ import annotations

import csv
import glob
import json
import os
import shutil


def write_job(state_dir: str, job: dict) -> None:
    os.makedirs(os.path.join(state_dir, "checkpoints", "posttrain"), exist_ok=True)
    with open(os.path.join(state_dir, "job.json"), "w", encoding="utf-8") as f:
        json.dump(job, f, indent=2)


def read_latest(state_dir: str) -> dict:
    try:
        with open(os.path.join(state_dir, "checkpoints", "posttrain",
                               "latest.json"), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def find_session_root(out_dir: str) -> str | None:
    for hit in glob.glob(os.path.join(out_dir, "**", "latest.json"),
                         recursive=True):
        ckpt = os.path.dirname(hit)
        if os.path.basename(ckpt) != "posttrain":
            continue
        checkpoints = os.path.dirname(ckpt)
        if os.path.basename(checkpoints) != "checkpoints":
            continue
        return os.path.dirname(checkpoints)
    return None


def merge_harvest(session_root: str, state_dir: str,
                  keep_buffer_dir: str | None = None) -> dict:
    """Copy a completed session into the state directory.

    Returns {"merged": bool, "reason": str, "next_episode": int}.
    """
    src = read_latest(session_root)
    dst = read_latest(state_dir)
    if (src and dst
            and str(src.get("tag", "")).lower() == str(dst.get("tag", "")).lower()
            and int(src.get("next_episode", -1)) <= int(dst.get("next_episode", -1))):
        return {"merged": False, "next_episode": int(dst.get("next_episode", 0)),
                "reason": (f"harvested next_ep={src.get('next_episode')} is not "
                           f"ahead of state next_ep={dst.get('next_episode')}")}
    preserved = None
    for sub in ("checkpoints/posttrain", "runs/posttrain", "data/pseudo_labels"):
        src_dir = os.path.join(session_root, sub)
        dst_dir = os.path.join(state_dir, sub)
        if not os.path.isdir(src_dir):
            continue
        if os.path.isdir(dst_dir):
            if sub == "checkpoints/posttrain":
                old = os.path.join(dst_dir, "buffer.npz")
                if os.path.exists(old) and not os.path.exists(
                        os.path.join(src_dir, "buffer.npz")):
                    preserved = os.path.join(keep_buffer_dir or state_dir,
                                             "buffer.keep.npz")
                    shutil.move(old, preserved)
            shutil.rmtree(dst_dir)
        os.makedirs(os.path.dirname(dst_dir), exist_ok=True)
        shutil.copytree(src_dir, dst_dir)
        if sub == "checkpoints/posttrain" and preserved:
            shutil.move(preserved, os.path.join(dst_dir, "buffer.npz"))
    keep = os.path.join(state_dir, "checkpoints", "posttrain", ".keep")
    if os.path.exists(keep):
        os.remove(keep)
    return {"merged": True, "reason": "",
            "next_episode": int(read_latest(state_dir).get("next_episode", 0) or 0)}


def metrics_snapshot(state_dir: str, tag: str) -> dict:
    """Last row of a target's metrics.csv, read directly.

    The watcher may be a few seconds behind; the decision needs the numbers
    from the session that just finished.
    """
    path = os.path.join(state_dir, "runs", "posttrain", tag, "metrics.csv")
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace",
                  newline="") as f:
            rows = list(csv.reader(f))
    except OSError:
        return {}
    if len(rows) < 2:
        return {}
    header, last = rows[0], rows[-1]
    out = {}
    for key, cell in zip(header, last):
        try:
            value = float(cell)
        except ValueError:
            out[key] = cell
            continue
        out[key] = None if value != value else value
    return out
