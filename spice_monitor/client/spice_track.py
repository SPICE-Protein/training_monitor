# SPDX-License-Identifier: AGPL-3.0-or-later

"""Zero-dependency tracker for training jobs.

Drop this one file next to a training script (or into a Kaggle kernel) and
call:

    import spice_track
    run = spice_track.init(server="https://monitor.example", token="spice_...",
                           project="<project id>", run="1hyq", config={"lr": 3e-4})
    run.log(step=1, b_q_mean=0.81, n_survivors=8)
    run.log_artifact("encoder", "checkpoints/ep12.pt", kind="model")
    run.finish()

Points are spooled to a local file and posted from a background thread. If
the server is unreachable nothing blocks and nothing is lost: the spool is
retried on the next flush, and `sync()` forces one.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import mimetypes
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

__all__ = ["init", "Run", "sync_all"]

# Cloudflare's bot rules reject urllib's default user agent with 403,
# which is exactly what a monitor behind a tunnel sees.
USER_AGENT = "spice-track/1.0"

# The dashboard routes a logged 3D asset to a renderer by media type, not by
# the media key, so a project that outputs meshes and one that outputs
# proteins can share the same panel type. Molecule formats are chemical/*,
# anything the mesh viewer understands is model/*.
MIME_BY_SUFFIX = {
    ".pdb": "chemical/x-pdb",
    ".ent": "chemical/x-pdb",
    ".cif": "chemical/x-cif",
    ".mmcif": "chemical/x-cif",
    ".glb": "model/gltf-binary",
    ".gltf": "model/gltf+json",
    ".obj": "model/obj",
    ".stl": "model/stl",
    ".ply": "application/ply",
}


def mime_for(path: str) -> str:
    """Best media type for a path, without trusting the OS mime table.

    macOS and Linux disagree on .pdb and know nothing about .glb, so the
    formats the viewers handle are spelled out here.
    """
    suffix = os.path.splitext(path)[1].lower()
    return MIME_BY_SUFFIX.get(
        suffix, mimetypes.guess_type(path)[0] or "application/octet-stream")


class Run:
    def __init__(self, server: str, token: str, project: str, key: str,
                 config: dict | None = None, spool_dir: str = ".spice_spool",
                 flush_seconds: float = 5.0):
        self.server = server.rstrip("/")
        self.token = token
        self.project = project
        self.key = key
        self._config = dict(config or {})
        self.spool = os.path.join(spool_dir, f"{project}_{key}.jsonl")
        os.makedirs(os.path.dirname(self.spool) or ".", exist_ok=True)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._batch: list[dict] = []
        self._thread = None
        self._flush_seconds = flush_seconds
        self._ensure_run()
        self._start()

    def log_config(self, config: dict, merge: bool = True) -> bool:
        """Send or merge run config after start-up.

        Framework callbacks learn hyperparameters at `fit` time, after
        `init` already created the run, so they merge them here. The run
        page reads the same `config` field either way.
        """
        if not isinstance(config, dict):
            return False
        updated = dict(self._config) if merge else {}
        updated.update(config)
        ok = self._post(f"/api/v1/projects/{self.project}/runs",
                        {"key": self.key, "name": self.key.upper(),
                         "config": updated})
        if ok:
            self._config = updated
        return ok

    def log_image(self, key: str, path: str, step: float = 0) -> bool:
        """Upload one file against this run. Best effort, not spooled.

        An image can be megabytes and the caller usually has it on disk
        anyway, so a failed upload loses that image and nothing else. The
        training loop never waits on more than one 10 second attempt.
        """
        return self._upload(key, path, step, mime_for(path))

    def log_structure(self, path: str, key: str = "structure",
                      step: float = 0) -> bool:
        """Upload a PDB or mmCIF; the model panel renders it in Mol*."""
        return self._upload(key, path, step, mime_for(path))

    def log_model(self, path: str, key: str = "model",
                  step: float = 0) -> bool:
        """Upload a mesh (glTF/GLB, OBJ, STL, PLY) for the model panel.

        Same panel type as log_structure. The media type decides which
        viewer loads it, so a diffusion model output and a protein are
        handled without switching panels.
        """
        return self._upload(key, path, step, mime_for(path))

    def log_dataset(self, name: str, path: str, *, note: str = "",
                    description: str = "") -> bool:
        """Register a directory as a dataset version.

        The manifest records every file's relative path, sha256 and size.
        Registering the same contents twice returns the existing version, so
        a retried job does not grow the version list. Hashing reads the files
        once in 1 MiB chunks; nothing is uploaded.
        """
        manifest = []
        for root, dirs, files in os.walk(path):
            dirs.sort()
            for filename in sorted(files):
                full = os.path.join(root, filename)
                try:
                    digest = hashlib.sha256()
                    with open(full, "rb") as f:
                        for chunk in iter(lambda: f.read(1 << 20), b""):
                            digest.update(chunk)
                    size = os.path.getsize(full)
                except OSError:
                    continue
                relative = os.path.relpath(full, path).replace(os.sep, "/")
                manifest.append({"path": relative, "sha256": digest.hexdigest(),
                                 "size": size})
                if len(manifest) >= 50000:
                    break
            if len(manifest) >= 50000:
                break
        if not manifest:
            return False
        made = self._send_json(
            "POST", f"/api/v1/projects/{self.project}/datasets",
            {"name": name, "description": description})
        if not made or not made.get("id"):
            return False
        out = self._send_json(
            "POST", f"/api/v1/projects/{self.project}/datasets/{made['id']}/versions",
            {"manifest": manifest, "note": note})
        return bool(out)

    def log_artifact(self, name: str, path: str | None = None, *,
                     uri: str = "", kind: str = "file",
                     role: str = "output") -> bool:
        """Register a versioned input or output in the project registry.

        A run that calls this with `role="input"` before training and
        `role="output"` after fills in the lineage graph. With `path` the
        bytes go to the server's blob store; with `uri` only the pointer is
        recorded. Best effort: a failed registration loses the link, not the
        training.
        """
        if path is None:
            return self._post(f"/api/v1/projects/{self.project}/artifacts",
                              {"name": name, "kind": kind, "uri": uri,
                               "run": self.key, "role": role})
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return False
        query = urllib.parse.urlencode({"name": name, "kind": kind,
                                        "run": self.key, "role": role})
        req = urllib.request.Request(
            f"{self.server}/api/v1/projects/{self.project}/artifacts/upload?{query}",
            data=data,
            headers={"Content-Type": mime_for(path),
                     "Authorization": f"Bearer {self.token}",
                     "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return 200 <= resp.status < 300
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def _upload(self, key: str, path: str, step: float,
                mime: str | None) -> bool:
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return False
        mime = mime or "application/octet-stream"
        query = urllib.parse.urlencode({"run": self.key, "key": key,
                                        "step": float(step)})
        req = urllib.request.Request(
            f"{self.server}/api/v1/projects/{self.project}/ingest/media?{query}",
            data=data,
            headers={"Content-Type": mime,
                     "Authorization": f"Bearer {self.token}",
                     "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return 200 <= resp.status < 300
        except (urllib.error.URLError, OSError, ValueError):
            return False

    # ------------------------------------------------------------- public
    def log(self, step: float, metrics: dict | None = None, **values) -> None:
        payload = dict(metrics or {})
        payload.update(values)
        now = time.time()
        points = [{"key": k, "step": float(step), "value": _num(v), "wall": now}
                  for k, v in payload.items()]
        with self._lock:
            self._batch.extend(points)
            self._spool(points)

    def summary(self, **values) -> None:
        self._post(f"/api/v1/projects/{self.project}/ingest/heartbeat",
                   {"run": self.key, "data": values})

    def finish(self, state: str = "finished") -> None:
        self.summary(state=state)
        self.sync()
        self._stop.set()

    def sync(self) -> None:
        with self._lock:
            pending = self._batch
            self._batch = []
        if not pending:
            return
        ok = self._post(f"/api/v1/projects/{self.project}/ingest/metrics",
                        {"run": self.key, "points": pending})
        if not ok:
            with self._lock:
                self._batch = pending + self._batch

    # ------------------------------------------------------------ private
    def _ensure_run(self) -> None:
        self._post(f"/api/v1/projects/{self.project}/runs",
                   {"key": self.key, "name": self.key.upper(),
                    "config": self._config, "state": "running"})

    def _start(self) -> None:
        def loop():
            while not self._stop.wait(self._flush_seconds):
                try:
                    self.sync()
                except Exception:  # noqa: BLE001 - never kill training
                    pass
            self.sync()

        self._thread = threading.Thread(target=loop, daemon=True,
                                        name=f"spice-track-{self.key}")
        self._thread.start()
        atexit.register(self._atexit)

    def _atexit(self) -> None:
        try:
            self.sync()
        except Exception:  # noqa: BLE001
            pass

    def _spool(self, points: list[dict]) -> None:
        try:
            with open(self.spool, "a", encoding="utf-8") as f:
                for point in points:
                    f.write(json.dumps(point) + "\n")
        except OSError:
            pass

    def _send_json(self, method: str, path: str, body: dict) -> dict | None:
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            self.server + path, data=data, method=method,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.token}",
                     "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8") or "{}")
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def _post(self, path: str, body: dict) -> bool:
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            self.server + path, data=data,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.token}",
                     "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return 200 <= resp.status < 300
        except (urllib.error.URLError, OSError, ValueError):
            return False


def _num(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return None if v != v else v


_runs: list[Run] = []


def init(server: str, token: str, project: str, run: str,
         config: dict | None = None, **kwargs) -> Run:
    r = Run(server, token, project, run, config, **kwargs)
    _runs.append(r)
    return r


def sync_all() -> None:
    for r in _runs:
        r.sync()