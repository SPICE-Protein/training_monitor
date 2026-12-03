# SPDX-License-Identifier: AGPL-3.0-or-later

"""Publishing a project's state directory to the execution platform.

A local session reads the state where it already lives. Kaggle cannot, so the
state is packed as one zip and uploaded as a private dataset version before
each push. The layout inside the directory belongs to the pipeline profile;
this module only packs and publishes it.
"""
from __future__ import annotations

import json
import os
import zipfile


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


def for_session(adapter, state_dir: str, pkg_dir: str = ""):
    """The store a session uses to publish its state, if it has one."""
    if adapter is not None and adapter.name == "kaggle" and state_dir:
        return KaggleStateStore(adapter, state_dir,
                                pkg_dir or state_dir.rstrip(os.sep) + "_pkg")
    return LocalStateStore(state_dir)
