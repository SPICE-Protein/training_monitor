# SPDX-License-Identifier: AGPL-3.0-or-later

"""Run a training command on this host.

Useful for smoke tests and for single-machine training that does not need a
platform. The command is started with `subprocess.Popen`, its output is
appended to a log file, and `status` reads the process table entry.
"""
from __future__ import annotations

import glob
import os
import shlex
import subprocess

from .base import AdapterError, JobSpec


class LocalAdapter:
    name = "local"
    capabilities = frozenset({"push", "status", "output", "logs"})

    def __init__(self, command: str = "", cwd: str = "",
                 log_path: str = "", output_dir: str = ""):
        self.command = command
        self.cwd = cwd or os.getcwd()
        self.log_path = log_path or os.path.join(self.cwd, "local_run.log")
        self.output_dir = output_dir or self.cwd
        self._proc: subprocess.Popen | None = None

    def probe(self) -> dict:
        return {"command": self.command, "cwd": self.cwd,
                "running": bool(self._proc and self._proc.poll() is None)}

    def push(self, spec: JobSpec) -> str:
        command = spec.extra.get("command") or self.command
        if not command:
            raise AdapterError("local adapter needs a command")
        os.makedirs(os.path.dirname(self.log_path) or ".", exist_ok=True)
        log = open(self.log_path, "ab")
        self._proc = subprocess.Popen(
            shlex.split(command), cwd=self.cwd, stdout=log, stderr=log,
            env={**os.environ, **(spec.env or {})})
        return f"pid:{self._proc.pid}"

    def status(self, external_id: str = "") -> str:
        if self._proc is None:
            return "unknown"
        code = self._proc.poll()
        if code is None:
            return "running"
        return "complete" if code == 0 else "error"

    def output(self, external_id: str, pattern: str, dest: str) -> list[str]:
        return sorted(glob.glob(os.path.join(self.output_dir, pattern),
                                recursive=True))

    def logs(self, external_id: str = "") -> str:
        try:
            with open(self.log_path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()[-20000:]
        except OSError:
            return ""

    def cancel(self, external_id: str = "") -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()