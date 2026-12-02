# SPDX-License-Identifier: AGPL-3.0-or-later

"""The lineage state: one zip, versioned on the platform, merged back after
each session.

`merge_harvest` refuses an output whose `next_episode` is not ahead of the
state already on disk. A kernel that mounted a stale dataset version can
finish later and hand back an older checkpoint; letting that through would
rewind the lineage.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import zipfile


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


def pack_state(state_dir: str, dst: str) -> str:
    """State must be a single zip file: Kaggle's --dir-mode nests zips."""
    tmp = dst + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        for root, dirs, files in os.walk(state_dir):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in files:
                if name in ("dataset-metadata.json",) or name.endswith(".tmp"):
                    continue
                path = os.path.join(root, name)
                z.write(path, os.path.relpath(path, state_dir))
    os.replace(tmp, dst)
    return dst


class LocalStateStore:
    """No versioning: the state directory is already where the next run reads."""
    kind = "local"

    def __init__(self, state_dir: str):
        self.state_dir = state_dir

    def prepare(self, message: str, create: bool = False) -> None:
        return None


class KaggleStateStore:
    kind = "kaggle"

    def __init__(self, adapter, state_dir: str, pkg_dir: str):
        self.adapter = adapter
        self.state_dir = state_dir
        self.pkg_dir = pkg_dir

    def prepare(self, message: str, create: bool = False) -> None:
        os.makedirs(self.pkg_dir, exist_ok=True)
        meta = os.path.join(self.pkg_dir, "dataset-metadata.json")
        if not os.path.exists(meta):
            with open(meta, "w", encoding="utf-8") as f:
                json.dump({"title": self.adapter.state_dataset.split("/")[-1],
                           "id": self.adapter.state_dataset,
                           "licenses": [{"name": "CC0-1.0"}]}, f, indent=2)
        dst = os.path.join(self.pkg_dir, "state.zip")
        pack_state(self.state_dir, dst)
        if create:
            self.adapter.create_state(self.pkg_dir)
        else:
            self.adapter.version_state(self.pkg_dir, message)
        try:
            os.remove(dst)
        except OSError:
            pass