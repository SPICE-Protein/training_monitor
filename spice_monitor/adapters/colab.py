# SPDX-License-Identifier: AGPL-3.0-or-later

"""Run a training command on a Colab runtime.

A session is: grab a runtime through the official API, upload a tarball of
the project directory, start a Jupyter kernel, launch the command as a
background process with a status file, then poll that file. Outputs and the
log are read over the runtime's Jupyter contents API, so polling one file
does not depend on keeping a websocket open for the whole run.

The runtime is deleted after its outputs are collected (or when the next
session starts) unless `keep_runtime` is set. The status file, the tarball
and the pid file all live under `_spice/<run>-<suffix>` in `/content`, which
is the root of the runtime's contents API.
"""
from __future__ import annotations

import base64
import fnmatch
import io
import json
import os
import re
import shlex
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field

from ..compute import colab as api
from .base import AdapterError, JobSpec

_SKIP = {".git", "__pycache__", ".venv", "venv", "node_modules", ".mypy_cache",
         ".pytest_cache", ".ruff_cache"}
_SAFE = re.compile(r"[^a-zA-Z0-9_.-]+")
_PROXY_HEADERS = {"X-Colab-Client-Agent": "spice-monitor"}


def _safe(text: str, limit: int = 40) -> str:
    return (_SAFE.sub("-", text).strip("-") or "run")[:limit]


def pack_folder(folder: str, max_mb: float = 64.0) -> bytes:
    """A gzipped tar of the source tree, without repositories or caches."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for root, folders, files in os.walk(folder):
            folders[:] = [name for name in folders if name not in _SKIP]
            for name in files:
                path = os.path.join(root, name)
                if os.path.islink(path) or not os.path.isfile(path):
                    continue
                relative = os.path.relpath(path, folder)
                archive.add(path, arcname=relative)
    body = buffer.getvalue()
    if len(body) > max_mb * 1024 * 1024:
        raise AdapterError(
            f"the upload is {len(body) / 1048576:.1f} MiB, over the "
            f"{max_mb:g} MiB limit; use a Git workspace or checkpoint "
            "dataset instead")
    return body


def _ws_url(url: str) -> str:
    if url.startswith("https://"):
        return "wss://" + url[len("https://"):]
    if url.startswith("http://"):
        return "ws://" + url[len("http://"):]
    return url


def _json_line(text: str) -> dict:
    for line in reversed((text or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    return {}


class _Kernel:
    """The small part of the Jupyter websocket protocol this adapter needs.

    `websocket-client` is an optional dependency: the base monitor keeps its
    standard-library footprint, and a deployment that does not use Colab
    never imports the package.
    """

    def __init__(self, base: str, token: str, kernel_id: str):
        self.base = base.rstrip("/")
        self.token = token
        self.kernel_id = kernel_id
        self.session = uuid.uuid4().hex
        self._ws = None
        self._lock = threading.Lock()

    def _connect(self) -> None:
        try:
            import websocket
        except ImportError as exc:
            raise AdapterError(
                "the Colab adapter needs websocket-client; install the "
                "`colab` extra") from exc
        params = urllib.parse.urlencode({
            "session_id": self.session,
            "authuser": "0",
            "colab-runtime-proxy-token": self.token,
        })
        url = (f"{_ws_url(self.base)}/api/kernels/"
               f"{urllib.parse.quote(self.kernel_id, safe='')}/channels?{params}")
        headers = [
            f"X-Colab-Runtime-Proxy-Token: {self.token}",
            "X-Colab-Client-Agent: spice-monitor",
        ]
        try:
            self._ws = websocket.create_connection(
                url, header=headers, timeout=30, enable_multithread=True)
        except Exception as exc:  # noqa: BLE001 - one clear adapter error
            raise AdapterError(f"could not open the Colab kernel: {exc}") from exc

    def close(self) -> None:
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:  # noqa: BLE001
                pass
        self._ws = None

    def execute(self, code: str, timeout: float = 120) -> str:
        """Run a cell and return its text output. Raises on a kernel error."""
        import websocket

        with self._lock:
            if self._ws is None:
                self._connect()
            msg_id = uuid.uuid4().hex
            message = {
                "header": {
                    "msg_id": msg_id, "username": "spice",
                    "session": self.session, "msg_type": "execute_request",
                    "version": "5.3",
                    "date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                },
                "parent_header": {},
                "metadata": {},
                "content": {
                    "code": code, "silent": False, "store_history": False,
                    "user_expressions": {}, "allow_stdin": False,
                    "stop_on_error": True,
                },
                "channel": "shell",
            }
            try:
                self._ws.send(json.dumps(message))
            except Exception as exc:  # noqa: BLE001
                raise AdapterError(f"the Colab kernel connection failed: {exc}" \
                                   ) from exc
            deadline = time.time() + max(1.0, timeout)
            outputs: list[str] = []
            idle = False
            reply: dict | None = None
            while time.time() < deadline:
                self._ws.settimeout(min(1.0, max(0.1, deadline - time.time())))
                try:
                    raw = self._ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                except Exception as exc:  # noqa: BLE001
                    raise AdapterError(
                        f"lost the Colab kernel connection: {exc}") from exc
                try:
                    msg = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                parent = (msg.get("parent_header") or {}).get("msg_id")
                if parent != msg_id:
                    continue
                kind = (msg.get("header") or {}).get("msg_type")
                content = msg.get("content") or {}
                if kind == "stream":
                    outputs.append(str(content.get("text") or ""))
                elif kind in ("execute_result", "display_data"):
                    data = content.get("data") or {}
                    outputs.append(str(data.get("text/plain") or ""))
                elif kind == "error":
                    detail = "\n".join(content.get("traceback") or [])
                    outputs.append(detail or
                                   f"{content.get('ename')}: {content.get('evalue')}")
                elif kind == "execute_reply":
                    reply = content
                    if idle:
                        break
                elif kind == "status" and content.get("execution_state") == "idle":
                    idle = True
                    if reply is not None:
                        break
            if not idle:
                raise AdapterError(
                    f"the Colab kernel did not finish within {timeout:g}s")
            if reply is None:
                # The reply can lose the race with the idle mark; wait a
                # moment for it without holding the caller for long.
                end = time.time() + 5
                while time.time() < end:
                    self._ws.settimeout(0.5)
                    try:
                        raw = self._ws.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    except Exception:  # noqa: BLE001
                        break
                    try:
                        msg = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    if (msg.get("header") or {}).get("msg_type") != "execute_reply":
                        continue
                    if (msg.get("parent_header") or {}).get("msg_id") != msg_id:
                        continue
                    reply = msg.get("content") or {}
                    break
            if reply and reply.get("status") == "error":
                detail = "\n".join(reply.get("traceback") or [])
                raise AdapterError(detail or reply.get(
                    "evalue", "the Colab cell failed"))
            return "".join(outputs)


@dataclass
class _Session:
    runtime_name: str
    kernel_id: str
    root: str
    external: str
    runtime: dict = field(default_factory=dict)
    kernel: _Kernel | None = None
    canceled: bool = False
    terminal: bool = False
    expires_at: float = 0.0


class ColabAdapter:
    name = "colab"
    capabilities = frozenset({"push", "status", "output", "logs", "cancel"})

    def __init__(self, credentials: str = "", command: str = "",
                 upload_dir: str = "", project_build_dir: str = "",
                 work_dir: str = "_spice", output_dir: str = ".",
                 output_pattern: str = "", accelerator: str = "auto",
                 shape: str = "", grab_minutes: float = 15.0,
                 setup: str = "", log_path: str = "_spice_run.log",
                 keep_runtime: bool = False, max_upload_mb: float = 64.0,
                 log=None):
        self.credentials = credentials
        self.command = command
        self.upload_dir = upload_dir or project_build_dir
        self.work_dir = work_dir
        self.output_dir = output_dir
        self.output_pattern = output_pattern or ""
        self.accelerator = accelerator or "auto"
        self.shape = shape
        self.grab_minutes = float(grab_minutes or 15.0)
        self.setup = setup
        self.log_name = log_path or "_spice_run.log"
        self.keep_runtime = bool(keep_runtime)
        self.max_upload_mb = float(max_upload_mb or 64.0)
        self.log = log or (lambda message: None)
        self._sessions: dict[str, _Session] = {}

    # ---------------------------------------------------------- credentials
    def _creds(self) -> dict:
        if not self.credentials:
            raise AdapterError(
                "the Colab adapter needs an account from Settings → Compute")
        try:
            return api.load_credentials(self.credentials)
        except ValueError as exc:
            raise AdapterError(str(exc)) from exc

    def _save(self, creds: dict) -> None:
        api.save_credentials(self.credentials, creds)

    def probe(self) -> dict:
        creds = self._creds()
        specs = api.eligible_specs(creds)
        self._save(creds)
        return {
            "account": creds.get("email") or creds.get("quota_project", ""),
            "quota_project": creds.get("quota_project", ""),
            "eligible": sorted({api.spec_name(spec) for spec in specs}),
        }

    # ------------------------------------------------------------- runtime
    def _connection(self, session: _Session) -> tuple[str, str]:
        """The runtime URL and a token that is not about to expire."""
        if not session.runtime or session.expires_at < time.time() + 300:
            creds = self._creds()
            runtime = api.get_runtime(creds, session.runtime_name)
            self._save(creds)
            if runtime is None:
                raise api.NotFound(
                    f"Colab runtime {session.runtime_name} is gone")
            session.runtime = runtime
            session.expires_at = _expiry(runtime)
        info = session.runtime.get("connectionInfo") or {}
        url, token = str(info.get("url") or ""), str(info.get("token") or "")
        if not url or not token:
            raise AdapterError("the Colab runtime returned no connection info")
        return url, token

    def _kernel(self, session: _Session) -> _Kernel:
        if session.kernel is None:
            url, token = self._connection(session)
            session.kernel = _Kernel(url, token, session.kernel_id)
        return session.kernel

    def _reconnect(self, session: _Session) -> None:
        if session.kernel is not None:
            session.kernel.close()
            session.kernel = None
        session.runtime = {}
        session.expires_at = 0.0
        self._kernel(session)

    # --------------------------------------------------------- Jupyter HTTP
    def _http(self, session: _Session, method: str, path: str,
              body: dict | None = None, params: dict | None = None,
              timeout: int = 300) -> dict:
        url, token = self._connection(session)
        query = {"authuser": "0", "colab-runtime-proxy-token": token}
        query.update(params or {})
        quoted = urllib.parse.quote(path.strip("/"), safe="/")
        endpoint = (f"{url.rstrip('/')}/api/{quoted}?"
                    f"{urllib.parse.urlencode(query)}")
        headers = {"X-Colab-Runtime-Proxy-Token": token, **_PROXY_HEADERS}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(endpoint, data=data, headers=headers,
                                         method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise FileNotFoundError(path) from exc
            raise AdapterError(
                f"Colab runtime answered HTTP {exc.code} for {path}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise AdapterError(
                f"could not reach the Colab runtime: {exc}") from exc

    def _contents(self, session: _Session, method: str, path: str,
                  body: dict | None = None, params: dict | None = None,
                  timeout: int = 300) -> dict:
        return self._http(session, method, f"contents/{path}", body,
                          params, timeout)

    def _mkdir(self, session: _Session, path: str) -> None:
        try:
            self._contents(session, "PUT", path, {"type": "directory"})
        except AdapterError:
            # Already there is the normal case after the first session; the
            # contents API answers 400 rather than 409 for that.
            pass

    # --------------------------------------------------------------- push
    def _pack(self, folder: str) -> bytes:
        return pack_folder(folder, self.max_upload_mb)

    def _env(self, spec: JobSpec) -> dict:
        env = {str(k): str(v) for k, v in (spec.env or {}).items()}
        env.update({
            "SPICE_RUN_KEY": spec.run_key,
            "SPICE_MAX_STEPS": str(spec.max_steps),
            "SPICE_MAX_HOURS": str(spec.max_hours),
        })
        if spec.extra.get("heartbeat_url"):
            env["SPICE_HEARTBEAT_URL"] = str(spec.extra["heartbeat_url"])
        if spec.extra.get("heartbeat_token"):
            env["SPICE_HEARTBEAT_TOKEN"] = str(
                spec.extra["heartbeat_token"])
        return env

    def _bootstrap(self, session: _Session, spec: JobSpec, command: str,
                   setup: str, env: dict) -> str:
        root = f"/content/{session.root}"
        run_script = "\n".join([
            "#!/bin/bash",
            f"cd {shlex.quote(root)} || exit 127",
            f"printf '{{\"state\":\"running\"}}' > "
            f"{shlex.quote(root + '/_spice_status.tmp')}",
            f"mv {shlex.quote(root + '/_spice_status.tmp')} "
            f"{shlex.quote(root + '/_spice_status.json')}",
            setup.strip(),
            "_spice_code=$?",
            "if [ \"$_spice_code\" -eq 0 ]; then",
            command,
            "_spice_code=$?",
            "fi",
            "_spice_state=done",
            "[ \"$_spice_code\" -ne 0 ] && _spice_state=error",
            "printf '{\"state\":\"%s\",\"code\":%s}' \"$_spice_state\" "
            "\"$_spice_code\" > "
            f"{shlex.quote(root + '/_spice_status.tmp')}",
            f"mv {shlex.quote(root + '/_spice_status.tmp')} "
            f"{shlex.quote(root + '/_spice_status.json')}",
            "",
        ])
        tar_path = f"/content/{session.root}/upload.tar.gz"
        return "\n".join([
            "import os, subprocess, tarfile",
            f"root = {root!r}",
            "os.makedirs(root, exist_ok=True)",
            f"with tarfile.open({tar_path!r}) as archive:",
            "    archive.extractall(root)",
            f"script = os.path.join(root, '_spice_run.sh')",
            "with open(script, 'w', encoding='utf-8') as handle:",
            f"    handle.write({run_script!r})",
            "env = os.environ.copy()",
            f"env.update({env!r})",
            "log = open(os.path.join(root, '_spice_run.log'), 'ab', "
            "buffering=0)",
            "proc = subprocess.Popen(['bash', script], cwd=root, "
            "stdout=log, stderr=subprocess.STDOUT, "
            "start_new_session=True, env=env)",
            "with open(os.path.join(root, '_spice_pid'), 'w', "
            "encoding='utf-8') as handle:",
            "    handle.write(str(proc.pid))",
            "print('SPICE_PID', proc.pid)",
            "",
        ])

    def push(self, spec: JobSpec) -> str:
        command = str(spec.extra.get("command") or self.command or "")
        if not command:
            raise AdapterError("the Colab adapter needs a command")
        folder = str(spec.extra.get("upload_dir") or self.upload_dir or "")
        if not folder or not os.path.isdir(folder):
            raise AdapterError(
                f"the Colab upload directory does not exist: {folder or '(empty)'}")
        tar = self._pack(folder)
        creds = self._creds()
        runtime = api.grab(
            creds, self.accelerator, self.shape,
            timeout=max(60.0, self.grab_minutes * 60), log=self.log)
        self._save(creds)
        name = str(runtime.get("name") or "")
        info = runtime.get("connectionInfo") or {}
        if not name or not info.get("url"):
            raise AdapterError("the Colab API returned an incomplete runtime")
        root = f"{self.work_dir.strip('/') or '_spice'}/" \
               f"{_safe(spec.run_key)}-{uuid.uuid4().hex[:8]}"
        session = _Session(runtime_name=name, kernel_id="", root=root,
                           external="", runtime=runtime,
                           expires_at=_expiry(runtime))
        try:
            self._mkdir(session, self.work_dir.strip("/") or "_spice")
            self._mkdir(session, root)
            self._contents(session, "PUT", f"{root}/upload.tar.gz", {
                "name": "upload.tar.gz", "path": f"{root}/upload.tar.gz",
                "type": "file", "format": "base64",
                "content": base64.b64encode(tar).decode("ascii"),
                "chunk": 1,
            })
            kernel = self._http(session, "POST", "kernels",
                                {"name": "python3"})
            session.kernel_id = str(kernel.get("id") or "")
            if not session.kernel_id:
                raise AdapterError("the Colab runtime started no kernel")
            session.external = "|".join(
                [session.runtime_name, session.kernel_id, session.root])
            setup = str(spec.extra.get("setup") or self.setup or "")
            cell = self._bootstrap(session, spec, command, setup,
                                   self._env(spec))
            self._kernel(session).execute(cell, timeout=900)
            self._sessions[session.external] = session
        except BaseException as exc:
            try:
                api.delete_runtime(creds, name)
            except Exception:  # noqa: BLE001 - best-effort leak prevention
                pass
            if session.kernel is not None:
                session.kernel.close()
            if isinstance(exc, FileNotFoundError):
                # The contents API answers 404 when the runtime is not ready
                # or the path did not land; callers only handle AdapterError.
                raise AdapterError(
                    f"the Colab runtime did not accept the upload: {exc}"
                ) from exc
            raise
        self._release_previous(session.external)
        self.log(f"colab: {spec.run_key} on {name}")
        return session.external

    def _release_previous(self, keep: str) -> None:
        if self.keep_runtime:
            return
        for external, session in list(self._sessions.items()):
            if external != keep and session.terminal:
                self._release(session)

    # -------------------------------------------------------------- status
    def _session(self, external: str) -> _Session:
        session = self._sessions.get(external)
        if session is not None:
            return session
        parts = (external or "").split("|", 2)
        if len(parts) != 3 or not parts[0].startswith("runtimes/"):
            raise AdapterError(f"not a Colab session id: {external!r}")
        session = _Session(runtime_name=parts[0], kernel_id=parts[1],
                           root=parts[2], external=external)
        self._sessions[external] = session
        return session

    def _status_cell(self, session: _Session) -> str:
        root = f"/content/{session.root}"
        return "\n".join([
            "import json",
            f"try:",
            f"    print(open({root + '/_spice_status.json'!r}).read())",
            "except OSError:",
            "    try:",
            f"        pid = int(open({root + '/_spice_pid'!r}).read())",
            f"        alive = open(f'/proc/{{pid}}/stat').read().split()[2] != 'Z'",
            "        print(json.dumps({'state': 'running' if alive else "
            "'error', 'code': 0 if alive else 137, 'pid': pid}))",
            "    except (OSError, ValueError):",
            "        print(json.dumps({'state': 'missing'}))",
            "",
        ])

    def status(self, external_id: str = "") -> str:
        session = self._session(external_id)
        if session.canceled:
            return "canceled"
        try:
            text = self._kernel(session).execute(
                self._status_cell(session), timeout=90)
        except (AdapterError, api.NotFound):
            try:
                self._reconnect(session)
                text = self._kernel(session).execute(
                    self._status_cell(session), timeout=90)
            except (AdapterError, api.NotFound) as exc:
                self.log(f"colab status: {exc}")
                return "error"
        state = _json_line(text).get("state")
        if state in ("done", "error"):
            session.terminal = True
            return "complete" if state == "done" else "error"
        if state == "missing":
            # The runtime was reset or the bootstrap cell never landed.
            return "unknown"
        return "running"

    # -------------------------------------------------------------- output
    def _walk(self, session: _Session, path: str) -> list[str]:
        try:
            listing = self._contents(session, "GET", path,
                                     params={"content": "1"})
        except FileNotFoundError:
            return []
        if listing.get("type") != "directory":
            return [path]
        files: list[str] = []
        for child in listing.get("content") or []:
            if not isinstance(child, dict):
                continue
            name = str(child.get("path") or "")
            if child.get("type") == "directory":
                files.extend(self._walk(session, name))
            elif child.get("type") == "file":
                files.append(name)
        return files

    def _download(self, session: _Session, remote: str, target: str) -> None:
        payload = self._contents(session, "GET", remote,
                                 params={"content": "1"}, timeout=600)
        content = payload.get("content") or ""
        fmt = payload.get("format")
        if fmt == "base64":
            data = base64.b64decode(content)
        elif fmt == "json":
            data = json.dumps(content, indent=2).encode("utf-8")
        else:
            data = str(content).encode("utf-8")
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "wb") as stream:
            stream.write(data)

    def output(self, external_id: str, pattern: str, dest: str) -> list[str]:
        session = self._session(external_id)
        wanted = self.output_pattern or pattern or ""
        relative_dir = self.output_dir.strip("/")
        start = session.root if relative_dir in ("", ".") \
            else f"{session.root}/{relative_dir}"
        os.makedirs(dest, exist_ok=True)
        base = os.path.abspath(dest)
        saved: list[str] = []
        try:
            for remote in self._walk(session, start):
                relative = remote[len(session.root) + 1:] \
                    if remote.startswith(session.root + "/") else remote
                if os.path.basename(relative).startswith("_spice_"):
                    continue
                if wanted and not (fnmatch.fnmatch(relative, wanted)
                                   or fnmatch.fnmatch(
                                       os.path.basename(relative), wanted)):
                    continue
                target = os.path.abspath(os.path.join(dest, relative))
                if not (target == base or target.startswith(base + os.sep)):
                    raise AdapterError(
                        f"refusing a path outside the output: {relative}")
                try:
                    self._download(session, remote, target)
                except FileNotFoundError:
                    # The listing and the download are separate calls; a file
                    # that disappeared between them is not a failed session.
                    continue
                saved.append(target)
        finally:
            if session.terminal or session.canceled:
                self._release(session)
        return saved

    def logs(self, external_id: str = "") -> str:
        session = self._session(external_id)
        try:
            payload = self._contents(
                session, "GET", f"{session.root}/{self.log_name}",
                params={"content": "1"})
        except (FileNotFoundError, AdapterError):
            return ""
        content = payload.get("content") or ""
        if payload.get("format") == "base64":
            try:
                content = base64.b64decode(content).decode(
                    "utf-8", "replace")
            except ValueError:
                return ""
        return str(content)[-20000:]

    # -------------------------------------------------------------- cancel
    def cancel(self, external_id: str = "") -> None:
        session = self._session(external_id)
        session.canceled = True
        cell = "\n".join([
            "import os, signal",
            f"try:",
            f"    os.killpg(int(open({f'/content/{session.root}/_spice_pid'!r}).read()), signal.SIGTERM)",
            "    print('killed')",
            "except Exception as exc:",
            "    print('no process:', exc)",
            "",
        ])
        try:
            self._kernel(session).execute(cell, timeout=30)
        except (AdapterError, api.NotFound):
            pass
        # Keep the runtime until `output` has collected whatever partial
        # files exist; the next push (or the job end) deletes it.

    def _release(self, session: _Session) -> None:
        if session.kernel is not None:
            session.kernel.close()
        if not self.keep_runtime and session.runtime_name:
            try:
                api.delete_runtime(self._creds(), session.runtime_name)
            except (ValueError, AdapterError) as exc:
                self.log(f"colab: could not delete {session.runtime_name}: {exc}")
        self._sessions.pop(session.external, None)


def _expiry(runtime: dict) -> float:
    info = runtime.get("connectionInfo") or {}
    text = str(info.get("expireTime") or "")
    if not text:
        return 0.0
    try:
        from datetime import datetime
        return datetime.fromisoformat(
            text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0
