# SPDX-License-Identifier: AGPL-3.0-or-later

"""Zero-dependency tracker for training jobs.

Generated from `training_monitor_client` 0.2.0 by `tools/bundle.py` in
that repository; edit the package, not this file.

Drop this one file next to a training script (or into a Kaggle kernel) and
call:

    import spice_track
    run = spice_track.init(server="https://monitor.example", token="spice_...",
                           project="<project id>", run="run-a",
                           config={"lr": 3e-4})
    run.log(step=1, loss=0.81, accuracy=0.7)
    run.log_artifact("encoder", "checkpoints/ep12.pt", kind="model")
    run.finish()

Points are spooled to a local file and posted from a background thread. If
the server is unreachable nothing blocks and nothing is lost: the spool is
retried on the next flush, and `sync()` forces one.
"""

from __future__ import annotations

__version__ = "0.2.0"
USER_AGENT = f"spice-track/{__version__}"



# ---------------------------------------------------------------- wire

import math
import secrets
import time

# Statuses worth repeating. A 409 or a 422 means the body is wrong and a
# retry would send the same wrong body; repeating it only delays the next
# real attempt.
RETRY_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})

def number(value):
    """A float a JSON body can carry, or None.

    `NaN` and `inf` are not JSON. A metric that produced one is dropped
    rather than sent as a value the server cannot store.
    """
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None

def points(step, values: dict, wall: float | None = None) -> list[dict]:
    """One metric point per finite value, all at the same step.

    Each point carries an id that is stable for the life of the record, so a
    batch the writer retries after a lost response is stored once: the server
    skips ids it already has instead of writing a second attempt at the step.
    """
    when = time.time() if wall is None else float(wall)
    batch = secrets.token_hex(8)
    out = []
    for index, (key, value) in enumerate(values.items()):
        v = number(value)
        if v is None:
            continue
        out.append({"id": f"{batch}-{index}", "key": str(key),
                    "step": float(step), "value": v, "wall": when})
    return out

def metrics_body(run: str, batch: list[dict]) -> dict:
    return {"run": run, "points": batch}

def heartbeat_body(run: str, data: dict, state: str | None = None) -> dict:
    body = {"run": run, "data": data}
    if state:
        body["state"] = state
    return body

def run_body(key: str, name: str, config: dict | None = None,
             state: str = "running", tags: list[str] | None = None) -> dict:
    """The registration body; absent fields are left for the server to keep.

    `config=None` and `tags=None` are omitted, not sent as empty values: a
    client that registers a run before it knows its hyperparameters must not
    erase what an earlier session or the harvest recorded.
    """
    body = {"key": key, "name": name, "state": state}
    if config is not None:
        body["config"] = config
    if tags is not None:
        body["tags"] = tags
    return body

def classify(status: int) -> str:
    """`ok`, `retry` or `drop` for an HTTP status (0 means no response)."""
    if status == 0 or 200 <= status < 300:
        return "ok" if status else "retry"
    return "retry" if status in RETRY_STATUSES else "drop"

def retry_after(headers) -> float | None:
    """Seconds from a `Retry-After` header, capped so a bad value cannot stall."""
    raw = None
    try:
        raw = headers.get("retry-after")
    except AttributeError:
        return None
    if not raw:
        return None
    try:
        return max(0.0, min(float(raw), 60.0))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- media

import mimetypes
import os

# Molecule files are chemical/*, meshes are model/*; the run page picks a
# viewer from the type, not from the media key.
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
    suffix = os.path.splitext(path)[1].lower()
    return MIME_BY_SUFFIX.get(
        suffix, mimetypes.guess_type(path)[0] or "application/octet-stream")


# ---------------------------------------------------------------- spool

import json
import os

class Spool:
    def __init__(self, path: str, limit_bytes: int):
        self.path = path
        self.limit_bytes = max(1, int(limit_bytes))
        self._dir = os.path.dirname(path) or "."
        # Made once here, not on every append: `log` runs at every step.
        try:
            os.makedirs(self._dir, exist_ok=True)
        except OSError:
            pass

    # ------------------------------------------------------------------ io
    def load(self) -> list[dict]:
        """Every readable record, in the order it was written.

        A half-written last line is what a killed process leaves behind;
        skipping it is the only sane answer, since the alternative is a run
        that refuses to upload anything after one bad byte.
        """
        records: list[dict] = []
        try:
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(record, dict):
                        records.append(record)
        except OSError:
            return []
        return records

    def append(self, records: list[dict]) -> None:
        if not records:
            return
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                for record in records:
                    f.write(json.dumps(record, separators=(",", ":")) + "\n")
        except OSError:
            # A read-only cache directory costs the replay, not the run.
            pass

    def save(self, records: list[dict]) -> None:
        """Replace the file with exactly `records`, atomically."""
        try:
            temp = self.path + ".tmp"
            with open(temp, "w", encoding="utf-8") as f:
                for record in records:
                    f.write(json.dumps(record, separators=(",", ":")) + "\n")
            os.replace(temp, self.path)
        except OSError:
            pass

    def clear(self) -> None:
        try:
            os.remove(self.path)
        except OSError:
            pass

    # -------------------------------------------------------------- budget
    def trim(self, records: list[dict]) -> list[dict]:
        """Drop the oldest records until the rest fit the byte budget.

        The newest points are the ones a dashboard can still use; replaying
        an hour-old step after a fresh one would only put the chart
        backwards. When the file is over budget the write is skipped in
        `append`, so this is the second line of defence.
        """
        total = 0
        kept: list[dict] = []
        for record in reversed(records):
            size = len(json.dumps(record, separators=(",", ":"))) + 1
            if total + size > self.limit_bytes:
                break
            total += size
            kept.append(record)
        kept.reverse()
        return kept


# ---------------------------------------------------------------- settings

import os
import secrets
import time
from dataclasses import dataclass, field

MODES = ("online", "offline", "disabled")
DEFAULT_SERVER = "http://127.0.0.1:8080"
DEFAULT_FLUSH_SECONDS = 5.0
DEFAULT_TELEMETRY_SECONDS = 15.0
DEFAULT_TIMEOUT = 10.0
DEFAULT_RETRIES = 4
DEFAULT_SPOOL_BYTES = 100 * 1024 * 1024

class ConfigError(ValueError):
    """A required setting is missing or contradictory."""

def _cache_root() -> str:
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(cache, "spice-monitor")

def _generated_run() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)

def _slug(value: str) -> str:
    out = "".join(ch if ch.isalnum() or ch in "-_." else "_"
                  for ch in str(value))
    return out.strip("_") or "run"

@dataclass(frozen=True)
class Settings:
    server: str
    token: str
    project: str
    run: str
    name: str = ""
    config: dict = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    mode: str = "online"
    spool_dir: str = ""
    flush_seconds: float = DEFAULT_FLUSH_SECONDS
    telemetry_interval: float = DEFAULT_TELEMETRY_SECONDS
    timeout: float = DEFAULT_TIMEOUT
    retries: int = DEFAULT_RETRIES
    spool_bytes: int = DEFAULT_SPOOL_BYTES
    rank: int | None = None
    world_size: int | None = None
    group: str = ""
    seed: int | None = None

    @property
    def is_primary_rank(self) -> bool:
        return self.rank is None or self.rank == 0

    @property
    def display_name(self) -> str:
        return self.name or self.run

    @property
    def online(self) -> bool:
        return self.mode == "online"

    @property
    def disabled(self) -> bool:
        return self.mode == "disabled"

    @property
    def spool_path(self) -> str:
        stem = f"{_slug(self.project)}_{_slug(self.run)}"
        return os.path.join(self.spool_dir, stem + ".jsonl")

def _opt_int(value, env_name: str) -> int | None:
    if value is not None:
        return int(value)
    raw = os.environ.get(env_name)
    if raw is not None and raw.lstrip("-").isdigit():
        return int(raw)
    return None

def resolve(*, server: str | None = None, token: str | None = None,
            project: str | None = None, run: str | None = None,
            name: str | None = None, config: dict | None = None,
            tags: list[str] | None = None, mode: str | None = None,
            spool_dir: str | None = None,
            flush_seconds: float | None = None,
            telemetry_interval: float | None = None,
            timeout: float | None = None,
            retries: int | None = None,
            spool_bytes: int | None = None,
            rank: int | None = None,
            world_size: int | None = None,
            group: str | None = None,
            seed: int | None = None) -> Settings:
    """Merge arguments, environment variables and defaults."""
    mode = (mode or os.environ.get("SPICE_MONITOR_MODE") or "online").lower()
    if mode not in MODES:
        raise ConfigError(f"mode must be one of {', '.join(MODES)}")
    server = (server or os.environ.get("SPICE_MONITOR_URL")
              or DEFAULT_SERVER).rstrip("/")
    token = token if token is not None else os.environ.get(
        "SPICE_MONITOR_TOKEN", "")
    project = project or os.environ.get("SPICE_PROJECT", "")
    if not project:
        raise ConfigError("project is required (SPICE_PROJECT)")
    run = run or os.environ.get("SPICE_RUN") or _generated_run()
    if mode == "online" and not token:
        raise ConfigError(
            "token is required for online mode (SPICE_MONITOR_TOKEN)")
    resolved_rank = _opt_int(rank, "RANK")
    resolved_world = _opt_int(world_size, "WORLD_SIZE")
    resolved_group = (group or os.environ.get("SPICE_GROUP") or "").strip()
    if not resolved_group and resolved_world and resolved_world > 1:
        addr = os.environ.get("MASTER_ADDR", "")
        port = os.environ.get("MASTER_PORT", "")
        if addr:
            resolved_group = f"{addr}:{port}" if port else addr
    if telemetry_interval is not None:
        tel_sec = float(telemetry_interval)
    else:
        raw_tel = os.environ.get("SPICE_MONITOR_TELEMETRY_INTERVAL")
        try:
            tel_sec = float(raw_tel) if raw_tel is not None else DEFAULT_TELEMETRY_SECONDS
        except ValueError:
            tel_sec = DEFAULT_TELEMETRY_SECONDS
    return Settings(
        server=server, token=token, project=project, run=run,
        name=name or run, config=dict(config or {}),
        tags=[str(tag) for tag in (tags or [])], mode=mode,
        spool_dir=spool_dir or os.environ.get("SPICE_MONITOR_SPOOL")
        or _cache_root(),
        flush_seconds=float(flush_seconds if flush_seconds is not None
                            else DEFAULT_FLUSH_SECONDS),
        telemetry_interval=tel_sec,
        timeout=float(timeout if timeout is not None else DEFAULT_TIMEOUT),
        retries=int(retries if retries is not None else DEFAULT_RETRIES),
        spool_bytes=int(spool_bytes if spool_bytes is not None
                        else DEFAULT_SPOOL_BYTES),
        rank=resolved_rank,
        world_size=resolved_world,
        group=resolved_group,
        seed=seed)


# ---------------------------------------------------------------- provenance

import os
import platform
import re
import shlex
import socket
import subprocess
import sys

_SECRET_FLAG = re.compile(
    r"(token|secret|password|passwd|api[-_]?key|access[-_]?key)", re.I)

def command_line(argv: list[str] | None = None) -> str:
    """The launch command with secret-looking flag values redacted.

    Provenance ends up in a dashboard that more than one person can read, so
    `--token abc` and `--api-key=abc` become `***`. A flag that takes the
    value as the next argument gets the same treatment.
    """
    args = list(sys.argv if argv is None else argv)
    out: list[str] = []
    redact_next = False
    for arg in args:
        if redact_next:
            out.append("***")
            redact_next = False
            continue
        name, sep, _ = arg.partition("=")
        if arg.startswith("-") and _SECRET_FLAG.search(name):
            out.append(f"{name}=***" if sep else arg)
            redact_next = not sep
        else:
            out.append(shlex.quote(arg))
    return " ".join(out)[:2000]

def _git_provenance(cwd: str, *, capture_diff: bool = True) -> dict:
    """Commit, branch, dirty flag and optional patch when inside a repo."""
    def git(*args):
        try:
            out = subprocess.run(["git", "-C", cwd, *args], capture_output=True,
                                 text=True, timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return out.stdout.strip() if out.returncode == 0 else None

    commit = git("rev-parse", "HEAD")
    if not commit:
        return {}
    found: dict = {
        "git_commit": commit,
        "git_branch": git("rev-parse", "--abbrev-ref", "HEAD") or "",
    }
    dirty = git("status", "--porcelain")
    if dirty is not None:
        found["git_dirty"] = bool(dirty)
        if dirty and capture_diff:
            patch = git("diff", "HEAD")
            if patch:
                cap = 256 * 1024
                if len(patch) > cap:
                    patch = patch[:cap] + "\n... [truncated]"
                found["git_patch"] = patch
    root = git("rev-parse", "--show-toplevel")
    if root:
        found["git_root"] = root
    return found

_ENV_PREFIXES = ("TORCH_", "NCCL_", "CUDA_", "HF_", "JAX_", "XLA_", "TF_", "SPICE_ADAPTER")
_ENV_EXACT = {"OMP_NUM_THREADS", "MKL_NUM_THREADS", "CONTAINER_IMAGE",
              "IMAGE_TAG", "PYTHONHASHSEED"}

def _env_provenance() -> dict[str, str]:
    out: dict[str, str] = {}
    for key, val in os.environ.items():
        if not (key in _ENV_EXACT or key.startswith(_ENV_PREFIXES)):
            continue
        if _SECRET_FLAG.search(key):
            out[key] = "***"
        else:
            out[key] = str(val)[:512]
    return out

def _dist_provenance() -> dict:
    dist: dict = {}
    for key, env_name in (("rank", "RANK"), ("local_rank", "LOCAL_RANK"),
                          ("world_size", "WORLD_SIZE")):
        raw = os.environ.get(env_name)
        if raw is not None and raw.lstrip("-").isdigit():
            dist[key] = int(raw)
    for key, env_name in (("master_addr", "MASTER_ADDR"),
                          ("master_port", "MASTER_PORT")):
        raw = os.environ.get(env_name)
        if raw:
            dist[key] = raw
    if not dist:
        return {}
    if dist.get("world_size", 1) <= 1 and "rank" not in dist:
        return {}
    return dist

def _lockfile_provenance(roots: list[str]) -> dict[str, str]:
    import hashlib
    for base in roots:
        if not base:
            continue
        for name in ("uv.lock", "poetry.lock", "requirements.txt"):
            path = os.path.join(base, name)
            if os.path.isfile(path):
                try:
                    h = hashlib.sha256()
                    with open(path, "rb") as fh:
                        for chunk in iter(lambda: fh.read(65536), b""):
                            h.update(chunk)
                    return {"name": name, "sha256": h.hexdigest()}
                except OSError:
                    continue
    return {}

def collect_provenance(cwd: str | None = None, *,
                       capture_diff: bool = True,
                       capture_env: bool = True) -> dict:
    """Every field a run card can show, with empty probes left out."""
    work_dir = cwd or os.getcwd()
    found: dict = {
        "command": command_line(),
        "cwd": work_dir,
        "host": socket.gethostname(),
        "platform": platform.platform(),
        "python": platform.python_version(),
    }
    found.update(_git_provenance(work_dir, capture_diff=capture_diff))
    torch = sys.modules.get("torch")
    jax = sys.modules.get("jax")
    packages = {}
    for name in ("torch", "lightning", "pytorch_lightning", "transformers",
                 "accelerate", "deepspeed", "vllm", "peft", "trl", "datasets",
                 "safetensors", "timm", "onnx", "tensorflow", "keras", "jax",
                 "equinox", "optax", "flax",
                 "numpy", "scipy", "sklearn", "optuna", "ray"):
        module = sys.modules.get(name)
        version = getattr(module, "__version__", None) if module else None
        if version:
            packages[name] = str(version)
    if torch is not None:
        found["torch"] = str(getattr(torch, "__version__", ""))
        try:
            found["cuda"] = str(torch.version.cuda or "")
            found["cuda_available"] = bool(torch.cuda.is_available())
            names = [torch.cuda.get_device_name(index)
                     for index in range(torch.cuda.device_count())]
            if names:
                found["gpus"] = names[:8]
        except Exception:  # noqa: BLE001 - a broken CUDA install is not fatal
            pass
    if jax is not None:
        found["jax"] = str(getattr(jax, "__version__", ""))
        if "gpus" not in found:
            try:
                devices = [getattr(dev, "device_kind", None) or str(dev)
                           for dev in jax.devices()[:8]]
                if devices:
                    found["gpus"] = devices
            except Exception:  # noqa: BLE001 - device probe must not fail init
                pass
    if packages:
        found["packages"] = packages
    if capture_env:
        env = _env_provenance()
        if env:
            found["env"] = env
        lock = _lockfile_provenance([work_dir, found.get("git_root", "")])
        if lock:
            found["lockfile"] = lock
    dist = _dist_provenance()
    if dist:
        found["dist"] = dist
    return {key: value for key, value in found.items()
            if value not in ("", None, [], {})}


# ---------------------------------------------------------------- _urllib_transport

import json
import os
import random
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

def _multipart(fields, files):
    """Encode form fields and file parts without a third-party library.

    `fields` holds `(name, value)` text pairs; `files` holds
    `(name, filename, body, content_type)` tuples. The server reads `paths`
    and `files` in their own order, so sending every text field first keeps
    `paths[i]` aligned with `files[i]`.
    """
    boundary = "----spice" + secrets.token_hex(8)
    parts = []
    for name, value in fields:
        parts.append(f"--{boundary}\r\n"
                     f'Content-Disposition: form-data; name="{name}"\r\n'
                     f"\r\n{value}\r\n".encode("utf-8"))
    for name, filename, body, content_type in files:
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"; '
            f'filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
            + body + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return boundary, b"".join(parts)

def _upload_timeout(size: int, base: float = 60.0) -> float:
    """A read timeout that scales with the body the server must hash.

    Mirrors `upload_timeout` in the package transport: one second per MiB,
    with a floor for small files. Without it a checkpoint hits the ordinary
    timeout and is sent again.
    """
    return max(base, 60.0, size / (1 << 20))

class Reply:
    """The outcome of one request after retries."""

    __slots__ = ("status", "body", "headers")

    def __init__(self, status: int = 0, body: bytes = b"", headers=None):
        self.status = status
        self.body = body
        self.headers = headers or {}

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self) -> dict:
        try:
            return json.loads(self.body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return {}

class Backoff:
    """Exponential delays with jitter; the same policy as the package."""

    def __init__(self, base: float = 0.5, cap: float = 30.0):
        self.base = base
        self.cap = cap

    def delay(self, attempt: int, hint: float | None = None) -> float:
        if hint is not None:
            return hint
        wait = min(self.cap, self.base * (2 ** attempt))
        return wait * random.uniform(0.75, 1.25)

    @staticmethod
    def again(verdict: str, attempt: int, retries: int) -> bool:
        return verdict == "retry" and attempt < retries

class SyncTransport:
    """Blocking HTTP over urllib, with the package's retry policy."""

    def __init__(self, server: str, token: str, *, timeout: float = 10.0,
                 retries: int = 4, backoff: Backoff | None = None):
        self.server = server.rstrip("/")
        self.timeout = timeout
        self.retries = max(0, int(retries))
        self.backoff = backoff or Backoff()
        self._headers = {"Authorization": f"Bearer {token}",
                         "User-Agent": USER_AGENT}

    def post_json(self, path: str, body: dict) -> Reply:
        return self._send("POST", path,
                          data=json.dumps(body).encode("utf-8"),
                          headers={"Content-Type": "application/json"})

    def post_bytes(self, path: str, data: bytes, content_type: str,
                   params: dict | None = None) -> Reply:
        return self._send("POST", path, data=data, params=params,
                          headers={"Content-Type": content_type})

    def put_bytes(self, path: str, data: bytes,
                  params: dict | None = None) -> Reply:
        """PUT a body with the monitor's auth headers, used by chunked upload."""
        return self._send("PUT", path, data=data, params=params,
                          headers={"Content-Type": "application/octet-stream"})

    def post_file(self, path: str, file_path: str, content_type: str,
                  params: dict | None = None) -> Reply:
        # http.client reads a file-like body in blocks, so a checkpoint is
        # not copied into memory. The size is set from the file so the
        # server can refuse an oversized upload before reading it.
        try:
            size = os.path.getsize(file_path)
        except OSError:
            return Reply()
        return self._send(
            "POST", path, opener=lambda: open(file_path, "rb"), params=params,
            headers={"Content-Type": content_type,
                     "Content-Length": str(size)},
            timeout=_upload_timeout(size, self.timeout))

    def put_file_url(self, url: str, file_path: str, content_type: str = "",
                     headers: dict | None = None) -> Reply:
        """PUT a file to a signed URL that carries its own authorization."""
        try:
            size = os.path.getsize(file_path)
        except OSError:
            return Reply()
        merged = dict(headers or {})
        if content_type:
            merged.setdefault("Content-Type", content_type)
        merged["Content-Length"] = str(size)
        reply = Reply()
        for attempt in range(2):
            try:
                with open(file_path, "rb") as handle:
                    request = urllib.request.Request(
                        url, data=handle, headers=merged, method="PUT")
                    with urllib.request.urlopen(
                            request,
                            timeout=_upload_timeout(size, self.timeout)
                    ) as response:
                        reply = Reply(response.status, response.read(),
                                      {key.lower(): value for key, value
                                       in response.headers.items()})
            except urllib.error.HTTPError as exc:
                reply = Reply(exc.code, exc.read(),
                              {key.lower(): value for key, value
                               in exc.headers.items()})
            except (urllib.error.URLError, OSError):
                reply = Reply()
            if reply.ok or (attempt == 0 and reply.status not in
                            (0, 408, 429, 500, 502, 503, 504)):
                break
            time.sleep(1.0)
        return reply

    def post_files(self, path: str, files: dict[str, str],
                   overwrite: bool = True) -> Reply:
        """Upload several files in one multipart request.

        Keys are workspace-relative destinations and values are local paths.
        The bodies are read up front, like the package transport: these are
        logs, and a bytes body works the same on every retry.
        """
        if not files:
            return Reply()
        fields = [("overwrite", "true" if overwrite else "false")]
        fields += [("paths", destination) for destination in files]
        parts, total = [], 0
        for destination, local in files.items():
            try:
                with open(local, "rb") as handle:
                    body = handle.read()
            except OSError:
                return Reply()
            total += len(body)
            parts.append(("files", os.path.basename(local), body,
                          mime_for(local)))
        boundary, payload = _multipart(fields, parts)
        return self._send(
            "POST", path, data=payload,
            headers={"Content-Type":
                     f"multipart/form-data; boundary={boundary}"},
            timeout=_upload_timeout(total, self.timeout))

    def get_json(self, path: str, params: dict | None = None) -> Reply:
        return self._send("GET", path, params=params)

    def close(self) -> None:
        pass

    def _send(self, method: str, path: str, *, data: bytes | None = None,
              opener=None, params: dict | None = None,
              headers: dict | None = None,
              timeout: float | None = None) -> Reply:
        url = self.server + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        merged = {**self._headers, **(headers or {})}
        reply = Reply()
        for attempt in range(self.retries + 1):
            handle = None
            try:
                payload = data
                if opener is not None:
                    handle = opener()
                    payload = handle
                request = urllib.request.Request(url, data=payload,
                                                 headers=merged, method=method)
                with urllib.request.urlopen(
                        request,
                        timeout=self.timeout if timeout is None
                        else timeout) as response:
                    reply = Reply(
                        response.status, response.read(),
                        {key.lower(): value
                         for key, value in response.headers.items()})
            except urllib.error.HTTPError as exc:
                # urllib raises on 4xx/5xx; the body and headers still matter
                # for Retry-After and the caller's error message.
                reply = Reply(
                    exc.code, exc.read() or b"",
                    {key.lower(): value
                     for key, value in (exc.headers or {}).items()})
            except (urllib.error.URLError, OSError, ValueError):
                reply = Reply()
            finally:
                if handle is not None:
                    handle.close()
            if not Backoff.again(classify(reply.status), attempt, self.retries):
                return reply
            time.sleep(self.backoff.delay(attempt,
                                          retry_after(reply.headers)))
        return reply


# ---------------------------------------------------------------- writer

import threading

BATCH_POINTS = 500

class Writer:
    def __init__(self, sender, project: str, run: str, spool: Spool,
                 flush_seconds: float = 5.0, batch: int = BATCH_POINTS):
        self.sender = sender          # SyncTransport, or None when offline
        self.run = run
        self.spool = spool
        self.batch = max(1, int(batch))
        self.flush_seconds = max(0.2, float(flush_seconds))
        self.path = f"/api/v1/projects/{project}/ingest/metrics"
        self._lock = threading.Lock()
        self._flushing = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.sent = 0
        self.failed = 0

        pending = spool.load()
        kept = spool.trim(pending)
        if len(kept) != len(pending):
            spool.save(kept)
        self._pending: list[dict] = kept
        self._bytes = self._size(kept)

    # ------------------------------------------------------------- control
    def start(self) -> None:
        if self._thread is not None:
            return

        def loop() -> None:
            # The transport never raises on network errors, but a bug in the
            # payload builder must not kill the only thread that uploads.
            while not self._stop.wait(self.flush_seconds):
                try:
                    self.flush()
                except Exception:  # noqa: BLE001 - the next tick retries
                    pass
            try:
                self.flush()
            except Exception:  # noqa: BLE001 - the spool keeps the points
                pass

        self._thread = threading.Thread(target=loop, daemon=True,
                                        name=f"spice-monitor-{self.run}")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=30)
            self._thread = None

    # ---------------------------------------------------------------- input
    def submit(self, points: list[dict]) -> None:
        if not points:
            return
        with self._lock:
            self._pending.extend(points)
            self.spool.append(points)
            self._bytes += self._size(points)
        if self._bytes > self.spool.limit_bytes:
            self._compact()

    @property
    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    # --------------------------------------------------------------- output
    def flush(self) -> bool:
        """Send what is queued. False if a batch failed and stayed queued."""
        if self.sender is None:
            return False
        with self._flushing:
            while True:
                with self._lock:
                    batch = self._pending[:self.batch]
                if not batch:
                    return True
                reply = self.sender.post_json(
                    self.path, metrics_body(self.run, batch))
                if not reply.ok:
                    self.failed += 1
                    return False
                with self._lock:
                    del self._pending[:len(batch)]
                    self._bytes = self._size(self._pending)
                    self.spool.save(self._pending)
                self.sent += len(batch)

    # -------------------------------------------------------------- private
    def _compact(self) -> None:
        with self._lock:
            kept = self.spool.trim(self._pending)
            self._pending = kept
            self._bytes = self._size(kept)
            self.spool.save(kept)

    @staticmethod
    def _size(records: list[dict]) -> int:
        # Rough is fine: the budget is 100 MiB and this only gates trimming.
        return sum(len(str(record)) + 16 for record in records)


# ---------------------------------------------------------------- telemetry

import os
import shutil
import subprocess
import threading
import time
from typing import Callable

_NVIDIA_QUERY = (
    "index,utilization.gpu,memory.used,memory.total,"
    "temperature.gpu,power.draw"
)

class _CpuState:
    def __init__(self) -> None:
        self.prev_total = 0
        self.prev_idle = 0

    def sample(self) -> dict[str, float]:
        try:
            with open("/proc/stat", "r", encoding="utf-8") as fh:
                line = fh.readline()
        except OSError:
            if hasattr(os, "getloadavg"):
                try:
                    load1, _, _ = os.getloadavg()
                    cpus = os.cpu_count() or 1
                    return {"sys/cpu_pct": round(min(100.0, load1 / cpus * 100.0), 2)}
                except OSError:
                    return {}
            return {}
        parts = line.split()
        if len(parts) < 5 or parts[0] != "cpu":
            return {}
        vals = [int(x) for x in parts[1:8] if x.isdigit()]
        if len(vals) < 4:
            return {}
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals)
        out: dict[str, float] = {}
        if self.prev_total > 0 and total > self.prev_total:
            dt = total - self.prev_total
            di = max(0, idle - self.prev_idle)
            out["sys/cpu_pct"] = round((1.0 - di / dt) * 100.0, 2)
        self.prev_total = total
        self.prev_idle = idle
        return out

def _sample_memory() -> dict[str, float]:
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            info: dict[str, int] = {}
            for line in fh:
                key, _, rest = line.partition(":")
                if key in ("MemTotal", "MemAvailable"):
                    num = rest.strip().split()[0]
                    if num.isdigit():
                        info[key] = int(num)
                if len(info) == 2:
                    break
    except OSError:
        return {}
    total_kb = info.get("MemTotal", 0)
    avail_kb = info.get("MemAvailable", 0)
    if total_kb <= 0:
        return {}
    used_mb = (total_kb - avail_kb) / 1024.0
    pct = (total_kb - avail_kb) / total_kb * 100.0
    return {
        "sys/ram_used_mb": round(used_mb, 1),
        "sys/ram_pct": round(pct, 2),
    }

def _sample_gpus_pynvml() -> dict[str, float] | None:
    try:
        import pynvml  # type: ignore[import-not-found]
    except Exception:
        return None
    try:
        pynvml.nvmlInit()
        count = pynvml.nvmlDeviceGetCount()
        out: dict[str, float] = {}
        for idx in range(min(count, 16)):
            handle = pynvml.nvmlDeviceGetHandleByIndex(idx)
            prefix = f"sys/gpu{idx}"
            try:
                util = pynvml.nvmlDeviceGetUtilizationRates(handle)
                out[f"{prefix}/util"] = float(util.gpu)
            except Exception:
                pass
            try:
                mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
                if mem.total:
                    out[f"{prefix}/mem_used_mb"] = round(mem.used / (1024 * 1024), 1)
                    out[f"{prefix}/mem_pct"] = round(mem.used / mem.total * 100.0, 2)
            except Exception:
                pass
            try:
                temp = pynvml.nvmlDeviceGetTemperature(
                    handle, pynvml.NVML_TEMPERATURE_GPU)
                out[f"{prefix}/temp_c"] = float(temp)
            except Exception:
                pass
            try:
                power = pynvml.nvmlDeviceGetPowerUsage(handle)
                out[f"{prefix}/power_w"] = round(power / 1000.0, 1)
            except Exception:
                pass
        return out
    except Exception:
        return None

def _float_or_none(text: str) -> float | None:
    s = text.strip()
    if not s or s.lower() in ("[n/a]", "n/a", "[not supported]"):
        return None
    try:
        return float(s)
    except ValueError:
        return None

def _sample_gpus_smi() -> dict[str, float]:
    if not shutil.which("nvidia-smi"):
        return {}
    try:
        res = subprocess.run(
            ["nvidia-smi", f"--query-gpu={_NVIDIA_QUERY}",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if res.returncode != 0:
        return {}
    out: dict[str, float] = {}
    for line in res.stdout.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 6:
            continue
        idx = parts[0]
        if not idx.isdigit():
            continue
        prefix = f"sys/gpu{idx}"
        util = _float_or_none(parts[1])
        mem_used = _float_or_none(parts[2])
        mem_total = _float_or_none(parts[3])
        temp = _float_or_none(parts[4])
        power = _float_or_none(parts[5])
        if util is not None:
            out[f"{prefix}/util"] = util
        if mem_used is not None:
            out[f"{prefix}/mem_used_mb"] = round(mem_used, 1)
            if mem_total and mem_total > 0:
                out[f"{prefix}/mem_pct"] = round(mem_used / mem_total * 100.0, 2)
        if temp is not None:
            out[f"{prefix}/temp_c"] = temp
        if power is not None:
            out[f"{prefix}/power_w"] = round(power, 1)
    return out

_DEFAULT_CPU = _CpuState()

def sample_system(cpu_state: _CpuState | None = None) -> dict[str, float]:
    """Return a flat dict of `sys/*` hardware metrics."""
    cpu = cpu_state or _DEFAULT_CPU
    metrics: dict[str, float] = {}
    metrics.update(cpu.sample())
    metrics.update(_sample_memory())
    gpus = _sample_gpus_pynvml()
    if gpus is None:
        gpus = _sample_gpus_smi()
    metrics.update(gpus)
    return metrics

class TelemetrySampler:
    """Periodically sample hardware metrics into a `Writer`."""

    def __init__(self, writer, interval_seconds: float = 15.0,
                 step_fn: Callable[[], float] | None = None):
        self._writer = writer
        self._interval = max(1.0, float(interval_seconds))
        self._step_fn = step_fn or (lambda: 0.0)
        self._cpu = _CpuState()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        # Prime CPU counters so the first tick has a valid delta.
        self._cpu.sample()
        self._thread = threading.Thread(
            target=self._loop, name="spice-telemetry", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                metrics = sample_system(self._cpu)
                if metrics:
                    step = float(self._step_fn())
                    self._writer.submit(points(step, metrics, time.time()))
            except Exception:
                # Never crash the training process because of telemetry.
                pass


# ---------------------------------------------------------------- run

import atexit
import hashlib
import os
import warnings

class Run:
    def __init__(self, settings: Settings, sender: SyncTransport | None = None):
        self.settings = settings
        self._closed = False
        self._base = f"/api/v1/projects/{settings.project}"
        self.transport = None if settings.disabled else (sender or (
            SyncTransport(settings.server, settings.token,
                          timeout=settings.timeout,
                          retries=settings.retries)
            if settings.online else None))
        self._config = dict(settings.config)
        if settings.group and "group" not in self._config:
            self._config["group"] = settings.group
        if settings.rank is not None and "rank" not in self._config:
            self._config["rank"] = settings.rank
        if settings.world_size is not None and "world_size" not in self._config:
            self._config["world_size"] = settings.world_size
        if settings.seed is not None and "seed" not in self._config:
            self._config["seed"] = settings.seed
        self._last_step = 0.0
        self.writer: Writer | None = None
        if not settings.disabled:
            self.writer = Writer(
                self.transport, settings.project, settings.run,
                Spool(settings.spool_path, settings.spool_bytes),
                settings.flush_seconds)
        self._telemetry: TelemetrySampler | None = None
        if self.writer is not None and settings.telemetry_interval > 0:
            self._telemetry = TelemetrySampler(
                self.writer, settings.telemetry_interval,
                step_fn=lambda: self._last_step)
        self._open()
        if self.writer is not None:
            self.writer.start()
        if self._telemetry is not None:
            self._telemetry.start()
        atexit.register(self._at_exit)

    # ---------------------------------------------------------------- write
    def log(self, step: float, metrics: dict | None = None,
            **values) -> None:
        """Record metric values at one step. Never blocks, never raises.

        `log(step=12, metrics={"loss": 0.3}, lr=3e-4)` and
        `log(12, loss=0.3, lr=3e-4)` mean the same thing. Values that are
        not finite numbers are dropped here rather than at the server.
        """
        if self._closed or self.writer is None:
            return
        self._last_step = float(step)
        payload = dict(metrics or {})
        payload.update(values)
        self.writer.submit(points(step, payload))

    def log_config(self, config: dict, merge: bool = True) -> bool:
        """Send or merge hyperparameters after the run exists.

        Framework callbacks learn settings at `fit` time, after `init`
        already created the row, so they merge them here.
        """
        if not isinstance(config, dict) or self.transport is None:
            return False
        updated = dict(self._config) if merge else {}
        updated.update(config)
        ok = self._post(self._base + "/runs", run_body(
            self.settings.run, self.settings.display_name, updated,
            tags=self.settings.tags or None))
        if ok:
            self._config = updated
        return ok

    def summary(self, **values) -> bool:
        """Merge fields into the run summary the dashboard shows."""
        if self.transport is None:
            return False
        return self._post(self._base + "/ingest/heartbeat",
                          heartbeat_body(self.settings.run, values))

    def sync(self) -> bool:
        """Flush queued metrics now. True if the queue emptied."""
        if self.writer is None:
            return False
        return self.writer.flush()

    @property
    def pending(self) -> int:
        """Points still waiting to be accepted by the server."""
        return self.writer.pending if self.writer is not None else 0

    def finish(self, state: str = "finished") -> bool:
        """Send what is queued, record the final state, and stop.

        The state goes in the heartbeat's own field, not in `data`, which is
        what moves the run row out of `running`. Returns True when no points
        are left for a later replay; `False` means they are on the spool and
        the next run with the same key will send them.
        """
        if not self._closed:
            if self._telemetry is not None:
                self._telemetry.stop()
            self.sync()
            if self.transport is not None:
                self._post(self._base + "/ingest/heartbeat",
                           heartbeat_body(self.settings.run, {}, state))
            self._closed = True
            if self.writer is not None:
                self.writer.stop()
            if self.transport is not None:
                self.transport.close()
        return self.writer is None or self.writer.pending == 0

    def __enter__(self) -> "Run":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        # A training step that raised ends the run as failed, which is what
        # the operator needs to see on the run page.
        self.finish("failed" if exc_type else "finished")

    # ---------------------------------------------------------------- media
    def log_image(self, key: str, path: str, step: float = 0) -> bool:
        return self._upload(key, path, step)

    def log_structure(self, path: str, key: str = "structure",
                      step: float = 0) -> bool:
        """Upload a PDB or mmCIF; the run page renders it in Mol*."""
        return self._upload(key, path, step)

    def log_model(self, path: str, key: str = "model",
                  step: float = 0) -> bool:
        """Upload a mesh (glTF/GLB, OBJ, STL, PLY) for the model panel."""
        return self._upload(key, path, step)

    # -------------------------------------------------------------- linkage
    def log_artifact(self, name: str, path: str | None = None, *,
                     uri: str = "", kind: str = "file",
                     role: str = "output") -> bool:
        """Register an input or output of this run in the project registry."""
        if self.transport is None:
            return False
        query = {"name": name, "kind": kind, "run": self.settings.run,
                 "role": role}
        if path is None:
            return self._post(self._base + "/artifacts",
                              {**query, "uri": uri})
        info = self.transport.get_json(self._base + "/artifacts/storage")
        direct = bool(info.json().get("direct")) if info.ok else False
        if direct and self._upload_direct(path, query):
            return True
        if self._upload_chunked(path, query):
            return True
        reply = self.transport.post_file(self._base + "/artifacts/upload",
                                         path, mime_for(path), query)
        return reply.ok

    def _upload_direct(self, path: str, query: dict) -> bool:
        try:
            size = os.path.getsize(path)
        except OSError:
            return False
        mime = mime_for(path)
        signed = self.transport.post_json(
            self._base + "/artifacts/presign",
            {"filename": os.path.basename(path), "mime": mime})
        data = signed.json() if signed.ok else {}
        upload = data.get("upload") or {}
        if not upload.get("url"):
            return False
        sent = self.transport.put_file_url(
            str(upload["url"]), path, mime, upload.get("headers") or {})
        if not sent.ok:
            return False
        return self._post(self._base + "/artifacts", {
            **query, "uri": data.get("uri", ""), "size": size,
            "meta": {"mime": mime}})

    def _upload_chunked(self, path: str, query: dict) -> bool:
        try:
            size = os.path.getsize(path)
        except OSError:
            return False
        mime = mime_for(path)
        start = self.transport.post_json(
            self._base + "/artifacts/uploads",
            {"filename": os.path.basename(path), "mime": mime, "size": size})
        data = start.json() if start.ok else {}
        upload_id = str(data.get("id") or "")
        if not upload_id:
            return False
        chunk = max(1, int(data.get("chunk_size") or (16 << 20)))
        base = f"{self._base}/artifacts/uploads/{upload_id}"
        offset = 0
        rewind = 0
        done = False
        try:
            with open(path, "rb") as handle:
                while True:
                    block = handle.read(chunk)
                    if not block:
                        break
                    reply = self.transport.put_bytes(
                        base, block, {"offset": offset})
                    if reply.status == 409:
                        body = reply.json()
                        received = body.get("received")
                        if received is None \
                                and isinstance(body.get("detail"), dict):
                            received = body["detail"].get("received")
                        if isinstance(received, int) and rewind < 3 \
                                and offset <= received <= offset + len(block):
                            rewind += 1
                            handle.seek(received)
                            offset = received
                            continue
                    if not reply.ok:
                        return False
                    offset += len(block)
            finish = self.transport.post_json(
                base + "/finish", {**query, "meta": {"mime": mime}})
            done = finish.ok
            return done
        finally:
            if not done:
                self.transport.delete(base)

    def upload_files(self, files: dict[str, str],
                     overwrite: bool = True) -> bool:
        """Copy local files into the project workspace.

        Keys are destinations relative to the workspace root (for example
        `runs/2026-01-02/events.log`), values are local paths. This is how a
        remote trainer leaves its logdir where the project's source watcher
        and the importers can read it.
        """
        if self.transport is None or not files:
            return False
        reply = self.transport.post_files(self._base + "/files/upload",
                                          files, overwrite)
        return reply.ok

    def import_path(self, importer: str, path: str,
                    run: str | None = None) -> bool:
        """Run a workspace importer (`tensorboard`, `visualdl`, ...).

        `path` is workspace-relative; `run` names the run the importer
        creates or appends to.
        """
        if self.transport is None:
            return False
        body = {"importer": importer, "path": path}
        if run:
            body["run"] = run
        return self._post(self._base + "/files/import", body)

    def log_dataset(self, name: str, path: str = "", *, note: str = "",
                    description: str = "", stats: dict | None = None,
                    external_uri: str = "") -> bool:
        """Register a directory or external URI as a dataset version.

        The manifest records each file's relative path, sha256 and size.
        Registering identical contents twice returns the existing version,
        so a retried job does not grow the list. Nothing is uploaded.
        """
        if self.transport is None:
            return False
        manifest = _manifest(path) if path else []
        if not manifest and not external_uri:
            return False
        made = self._send_json(self._base + "/datasets",
                               {"name": name, "description": description})
        if not made or not made.get("id"):
            return False
        body: dict = {"manifest": manifest, "note": note}
        if stats:
            body["stats"] = stats
        if external_uri:
            body["external_uri"] = external_uri
        out = self._send_json(
            f"{self._base}/datasets/{made['id']}/versions", body)
        return out is not None

    # -------------------------------------------------------------- private
    def _open(self) -> None:
        # Register the run (and its tags, if any) up front so it is visible
        # before the first flushed batch. An empty config is omitted rather
        # than sent as `{}`, which would erase what a previous session or the
        # harvest recorded.
        if self.transport is None:
            return
        self._post(self._base + "/runs", run_body(
            self.settings.run, self.settings.display_name,
            self._config or None, tags=self.settings.tags or None))

    def _upload(self, key: str, path: str, step: float) -> bool:
        if self.transport is None:
            return False
        reply = self.transport.post_file(
            self._base + "/ingest/media", path, mime_for(path),
            {"run": self.settings.run, "key": key, "step": float(step)})
        return reply.ok

    def _post(self, path: str, body: dict) -> bool:
        return self.transport.post_json(path, body).ok

    def _send_json(self, path: str, body: dict) -> dict | None:
        reply = self.transport.post_json(path, body)
        return reply.json() if reply.ok else None

    def _at_exit(self) -> None:
        if self._closed:
            return
        try:
            self.sync()
        except Exception:  # noqa: BLE001 - an exit hook must not raise
            pass

def _manifest(root: str, cap: int = 50000) -> list[dict]:
    out: list[dict] = []
    for parent, dirs, files in os.walk(root):
        dirs.sort()
        for filename in sorted(files):
            full = os.path.join(parent, filename)
            try:
                digest = hashlib.sha256()
                with open(full, "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        digest.update(chunk)
                size = os.path.getsize(full)
            except OSError:
                continue
            relative = os.path.relpath(full, root).replace(os.sep, "/")
            out.append({"path": relative, "sha256": digest.hexdigest(),
                        "size": size})
            if len(out) >= cap:
                # The server refuses a larger manifest, so a version built
                # from a capped list looks complete but is not. Say so rather
                # than register a partial dataset silently.
                warnings.warn(
                    f"dataset manifest capped at {cap} files; this version "
                    "does not cover the whole directory",
                    RuntimeWarning, stacklevel=2)
                return out
    return out



# ------------------------------------------------------------------ public
_runs: list[Run] = []


def init(server: str | None = None, token: str | None = None,
         project: str | None = None, run: str | None = None,
         name: str | None = None, config: dict | None = None,
         tags: list[str] | None = None, mode: str | None = None,
         capture_provenance: bool = True, **kwargs) -> Run:
    """Start (or resume) a run and return the handle.

    Credentials and names fall back to `SPICE_MONITOR_URL`,
    `SPICE_MONITOR_TOKEN`, `SPICE_PROJECT` and `SPICE_RUN`. `mode="offline"`
    spools without posting and `mode="disabled"` makes every call a no-op.
    """
    values = dict(config or {})
    if capture_provenance and "provenance" not in values:
        try:
            values["provenance"] = collect_provenance()
        except Exception:  # noqa: BLE001 - never break training start-up
            pass
    # A kernel's cache may be wiped between sessions; keep the old default
    # of a spool beside the working directory unless the caller moved it.
    if "spool_dir" not in kwargs and not os.environ.get("SPICE_MONITOR_SPOOL"):
        kwargs["spool_dir"] = ".spice_spool"
    handle = Run(resolve(server=server, token=token, project=project,
                         run=run, name=name, config=values, tags=tags,
                         mode=mode, **kwargs))
    _runs.append(handle)
    return handle


def sync_all() -> None:
    """Flush every run started from this module."""
    for handle in _runs:
        handle.sync()


__all__ = ["init", "sync_all", "Run", "collect_provenance", "mime_for",
           "__version__"]
