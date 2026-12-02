# SPDX-License-Identifier: AGPL-3.0-or-later

"""Slurm clusters.

Control goes through `sbatch`, `squeue`, `sacct` and `scancel`. Everything is
local when the monitor runs on the login node or on a shared filesystem; set
`ssh_host` to drive the controller from another machine. `log_path` is a
Slurm output template (`%j` is the job id); `output_dir` is where a finished
job leaves harvestable files.
"""
from __future__ import annotations

import glob
import os
import re
import shlex
import shutil
import subprocess

from .base import AdapterError, JobSpec

# sacct/squeue state -> the four words the executor understands.
STATES = {
    "COMPLETED": "complete",
    "RUNNING": "running",
    "COMPLETING": "running",
    "SUSPENDED": "running",
    "PENDING": "pending",
    "CONFIGURING": "pending",
    "REQUEUED": "pending",
    "RESIZING": "pending",
    "FAILED": "error",
    "TIMEOUT": "error",
    "NODE_FAIL": "error",
    "OUT_OF_MEMORY": "error",
    "BOOT_FAIL": "error",
    "DEADLINE": "error",
    "SPECIAL_EXIT": "error",
    "CANCELLED": "canceled",
    "PREEMPTED": "canceled",
    "REVOKED": "canceled",
}


def map_state(raw: str) -> str:
    """First word of a sacct/squeue state, minus the '+' suffix."""
    text = (raw or "").strip()
    if not text:
        return "unknown"
    word = text.split()[0].rstrip("+").upper()
    return STATES.get(word, "unknown")


class SlurmAdapter:
    name = "slurm"
    capabilities = frozenset({"push", "status", "output", "logs", "cancel"})

    def __init__(self, command: str = "", cwd: str = "", partition: str = "",
                 account: str = "", time_limit: str = "",
                 log_path: str = "slurm-%j.out", output_dir: str = "",
                 ssh_host: str = "", ssh_identity: str = "",
                 job_name: str = "spice-job",
                 sbatch: str = "sbatch", squeue: str = "squeue",
                 sacct: str = "sacct", scancel: str = "scancel",
                 ssh: str = "ssh", scp: str = "scp"):
        self.command = command
        self.cwd = cwd
        self.partition = partition
        self.account = account
        self.time_limit = str(time_limit or "")
        self.log_path = log_path or "slurm-%j.out"
        self.output_dir = output_dir
        self.ssh_host = ssh_host
        self.ssh_identity = ssh_identity
        self.job_name = job_name
        self.sbatch = sbatch
        self.squeue = squeue
        self.sacct = sacct
        self.scancel = scancel
        self.ssh = ssh
        self.scp = scp

    # ---------------------------------------------------------- plumbing
    def _raw(self, argv: list[str], check: bool = True):
        proc = subprocess.run(argv, text=True, capture_output=True)
        if check and proc.returncode != 0:
            raise AdapterError(
                f"{' '.join(argv[:2])} failed: "
                f"{(proc.stdout + proc.stderr).strip()[:800]}")
        return proc

    def _ssh(self, remote: str) -> list[str]:
        argv = [self.ssh]
        if self.ssh_identity:
            argv += ["-i", self.ssh_identity,
                     "-o", "BatchMode=yes",
                     "-o", "StrictHostKeyChecking=accept-new"]
        return argv + [self.ssh_host, remote]

    def _cluster(self, argv: list[str], check: bool = True):
        """Run a Slurm command locally, or on the controller over ssh."""
        if self.ssh_host:
            return self._raw(self._ssh(shlex.join(argv)), check=check)
        return self._raw(list(argv), check=check)

    def _log_file(self, external_id: str) -> str:
        return (self.log_path.replace("%j", external_id)
                .replace("%J", external_id)
                .replace("%x", self.job_name))

    def probe(self) -> dict:
        found = {}
        for name, binary in (("sbatch", self.sbatch), ("sacct", self.sacct),
                             ("squeue", self.squeue)):
            if self.ssh_host:
                proc = self._cluster(["sh", "-lc", f"command -v {binary}"],
                                     check=False)
                found[name] = proc.returncode == 0
            else:
                found[name] = bool(shutil.which(binary))
        return {"host": self.ssh_host or "local", **found}

    # ------------------------------------------------------------- jobs
    def push(self, spec: JobSpec) -> str:
        command = (spec.extra.get("command") or self.command).strip()
        script = (spec.extra.get("script") or "").strip()
        if not command and not script:
            raise AdapterError("slurm adapter needs a command or a script")
        job_name = (spec.run_key or self.job_name)[:80]

        argv = [self.sbatch, "--parsable", "--job-name", job_name,
                "--output", self.log_path]
        if self.partition:
            argv += ["--partition", self.partition]
        if self.account:
            argv += ["--account", self.account]
        if self.time_limit:
            argv += ["--time", self.time_limit]
        if self.cwd:
            argv += ["--chdir", self.cwd]
        argv += [script] if script else ["--wrap", command]

        proc = self._cluster(argv)
        job_id = (proc.stdout or "").strip().split(";")[0].strip()
        if not job_id:
            raise AdapterError("sbatch returned no job id")
        return job_id

    def status(self, external_id: str = "") -> str:
        if not external_id:
            return "unknown"
        proc = self._cluster(
            [self.sacct, "-j", external_id, "--noheader", "--parsable2",
             "-o", "State"], check=False)
        for line in (proc.stdout or "").splitlines():
            if line.strip():
                return map_state(line)
        proc = self._cluster(
            [self.squeue, "-j", external_id, "--noheader", "-o", "%T"],
            check=False)
        for line in (proc.stdout or "").splitlines():
            if line.strip():
                return map_state(line)
        return "unknown"

    def output(self, external_id: str, pattern: str, dest: str) -> list[str]:
        """Copy harvest files into `dest`, keeping their relative paths.

        The executor searches for `checkpoints/posttrain/latest.json` under
        `dest`, so flattening would break the merge. `pattern` is a regular
        expression matched against the path relative to `output_dir`, the
        same form the executor uses for Kaggle.
        """
        if not self.output_dir:
            return []
        os.makedirs(dest, exist_ok=True)
        if self.ssh_host:
            # scp cannot apply a Python regex remotely; take the tree.
            scp = [self.scp]
            if self.ssh_identity:
                scp += ["-i", self.ssh_identity, "-o", "BatchMode=yes",
                        "-o", "StrictHostKeyChecking=accept-new"]
            scp += ["-r", f"{self.ssh_host}:{self.output_dir}/.", dest]
            self._raw(scp, check=False)
            return sorted(glob.glob(os.path.join(dest, "**", "*"), recursive=True))

        matcher = re.compile(pattern)
        copied = []
        for root, _, files in os.walk(self.output_dir):
            for name in files:
                path = os.path.join(root, name)
                rel = os.path.relpath(path, self.output_dir)
                if not matcher.search(rel):
                    continue
                target = os.path.join(dest, rel)
                os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
                shutil.copy2(path, target)
                copied.append(target)
        return copied

    def logs(self, external_id: str = "") -> str:
        if not external_id:
            return ""
        proc = self._cluster(["cat", self._log_file(external_id)], check=False)
        return (proc.stdout or "")[-20000:]

    def cancel(self, external_id: str = "") -> None:
        if not external_id:
            raise AdapterError("no slurm job id to cancel")
        self._cluster([self.scancel, external_id])