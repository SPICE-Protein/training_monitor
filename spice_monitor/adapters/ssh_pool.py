# SPDX-License-Identifier: AGPL-3.0-or-later

"""SSH bare-metal GPU pool adapter.

Schedules training commands across one or more SSH-reachable hosts without
requiring Slurm or Kubernetes. `probe()` inspects free GPUs via `nvidia-smi`;
`push()` selects a host with enough free GPUs, sets `CUDA_VISIBLE_DEVICES`,
starts the process detached and returns `<host>:<pid>`.
"""
from __future__ import annotations

import os
import secrets
import shlex
import subprocess

from .base import AdapterError, JobSpec


def _parse_hosts(raw) -> list[str]:
    if isinstance(raw, (list, tuple)):
        return [str(h).strip() for h in raw if str(h).strip()]
    text = str(raw or "").replace("\n", ",")
    return [h.strip() for h in text.split(",") if h.strip()]


def _free_gpus_from_smi(stdout: str) -> list[str]:
    free: list[str] = []
    for line in stdout.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4 or not parts[0].isdigit():
            continue
        try:
            util = float(parts[1])
            mem_used = float(parts[2])
        except ValueError:
            continue
        if util < 15.0 and mem_used < 512.0:
            free.append(parts[0])
    return free


class SshPoolAdapter:
    name = "ssh_pool"
    capabilities = frozenset({"push", "status", "output", "logs", "cancel"})

    def __init__(self, hosts="", command: str = "", cwd: str = "",
                 gpus_per_job: int = 1, log_dir: str = "/tmp/spice-jobs",
                 output_dir: str = "", ssh_identity: str = "",
                 ssh: str = "ssh", scp: str = "scp",
                 runner=None):
        self.hosts = _parse_hosts(hosts)
        self.command = command
        self.cwd = cwd or "."
        self.gpus_per_job = max(0, int(gpus_per_job or 0))
        self.log_dir = log_dir or "/tmp/spice-jobs"
        self.output_dir = output_dir
        self.ssh_identity = ssh_identity
        self.ssh = ssh
        self.scp = scp
        self._runner = runner or subprocess.run

    def _ssh_cmd(self, host: str, remote: str) -> list[str]:
        argv = [self.ssh, "-o", "BatchMode=yes",
                "-o", "StrictHostKeyChecking=accept-new",
                "-o", "ConnectTimeout=5"]
        if self.ssh_identity:
            argv += ["-i", self.ssh_identity]
        return argv + [host, remote]

    def _run_remote(self, host: str, remote: str, check: bool = True):
        proc = self._runner(self._ssh_cmd(host, remote),
                            text=True, capture_output=True)
        if check and proc.returncode != 0:
            raise AdapterError(
                f"ssh {host} failed: {(proc.stdout + proc.stderr).strip()[:600]}")
        return proc

    def _host_gpus(self, host: str) -> list[str]:
        proc = self._run_remote(
            host,
            "nvidia-smi --query-gpu=index,utilization.gpu,memory.used,memory.total "
            "--format=csv,noheader,nounits",
            check=False,
        )
        if proc.returncode != 0:
            return []
        return _free_gpus_from_smi(proc.stdout)

    def probe(self) -> dict:
        if not self.hosts:
            return {"ok": False, "error": "no hosts configured"}
        nodes: dict[str, dict] = {}
        total_free = 0
        for host in self.hosts:
            ping = self._run_remote(host, "echo ok", check=False)
            if ping.returncode != 0:
                nodes[host] = {"reachable": False, "free_gpus": []}
                continue
            free = self._host_gpus(host)
            total_free += len(free)
            nodes[host] = {"reachable": True, "free_gpus": free}
        return {"ok": any(n["reachable"] for n in nodes.values()),
                "total_free_gpus": total_free, "hosts": nodes}

    def _select_host(self) -> tuple[str, list[str]]:
        if not self.hosts:
            raise AdapterError("ssh_pool requires at least one host")
        if self.gpus_per_job == 0:
            for host in self.hosts:
                if self._run_remote(host, "echo ok", check=False).returncode == 0:
                    return host, []
            raise AdapterError("no reachable host in ssh_pool")
        best_host = ""
        best_gpus: list[str] = []
        for host in self.hosts:
            free = self._host_gpus(host)
            if len(free) >= self.gpus_per_job and len(free) > len(best_gpus):
                best_host, best_gpus = host, free
        if not best_host:
            raise AdapterError(
                f"no host has {self.gpus_per_job} free GPU(s) in ssh_pool")
        return best_host, best_gpus[:self.gpus_per_job]

    def push(self, spec: JobSpec) -> str:
        cmd = (spec.extra.get("command") or self.command).strip()
        if not cmd:
            raise AdapterError("ssh_pool requires a command")
        host, gpus = self._select_host()
        job_tag = f"{spec.run_key or 'job'}-{secrets.token_hex(3)}"
        log_file = f"{self.log_dir.rstrip('/')}/{job_tag}.log"
        rc_file = f"{log_file}.rc"

        env_vars = {
            "SPICE_RUN_KEY": str(spec.run_key or ""),
            "SPICE_MAX_STEPS": str(spec.max_steps),
            "SPICE_MAX_HOURS": str(spec.max_hours),
        }
        if gpus:
            env_vars["CUDA_VISIBLE_DEVICES"] = ",".join(gpus)
        if spec.env:
            for k, v in spec.env.items():
                env_vars[str(k)] = str(v)
        exports = " ".join(
            f"{k}={shlex.quote(v)}" for k, v in env_vars.items())
        inner = f"cd {shlex.quote(self.cwd)} && {exports} {cmd}; echo $? > {shlex.quote(rc_file)}"
        remote = (
            f"mkdir -p {shlex.quote(self.log_dir)} && "
            f"nohup sh -c {shlex.quote(inner)} > {shlex.quote(log_file)} 2>&1 < /dev/null & "
            f"echo $!"
        )
        proc = self._run_remote(host, remote)
        pid = proc.stdout.strip().splitlines()[-1].strip()
        if not pid.isdigit():
            raise AdapterError(f"unexpected pid from {host}: {pid!r}")
        return f"{host}:{pid}:{log_file}"

    @staticmethod
    def _split_id(external_id: str) -> tuple[str, str, str]:
        parts = (external_id or "").split(":", 2)
        if len(parts) < 2:
            raise AdapterError(f"invalid ssh_pool external_id: {external_id!r}")
        return parts[0], parts[1], parts[2] if len(parts) > 2 else ""

    def status(self, external_id: str = "") -> str:
        host, pid, log_file = self._split_id(external_id)
        rc_file = f"{log_file}.rc" if log_file else ""
        check = (f"if kill -0 {shlex.quote(pid)} 2>/dev/null; then echo running; "
                 f"elif [ -f {shlex.quote(rc_file)} ]; then "
                 f"rc=$(cat {shlex.quote(rc_file)}); "
                 f"[ \"$rc\" = \"0\" ] && echo complete || echo error; "
                 f"else echo error; fi")
        proc = self._run_remote(host, check, check=False)
        if proc.returncode != 0:
            return "unknown"
        state = proc.stdout.strip().splitlines()[-1].strip().lower()
        return state if state in ("running", "complete", "error") else "unknown"

    def logs(self, external_id: str = "") -> str:
        host, _, log_file = self._split_id(external_id)
        if not log_file:
            return ""
        proc = self._run_remote(
            host, f"tail -n 200 {shlex.quote(log_file)} 2>/dev/null || true",
            check=False)
        return proc.stdout

    def output(self, external_id: str, pattern: str, dest: str) -> list[str]:
        host, _, _ = self._split_id(external_id)
        out_dir = self.output_dir or self.cwd
        os.makedirs(dest, exist_ok=True)
        remote_glob = f"{out_dir.rstrip('/')}/{pattern or '*'}"
        argv = [self.scp, "-o", "BatchMode=yes"]
        if self.ssh_identity:
            argv += ["-i", self.ssh_identity]
        argv += [f"{host}:{remote_glob}", dest]
        proc = self._runner(argv, text=True, capture_output=True)
        if proc.returncode != 0:
            return []
        return [os.path.join(dest, name) for name in sorted(os.listdir(dest))]

    def cancel(self, external_id: str = "") -> None:
        host, pid, _ = self._split_id(external_id)
        self._run_remote(
            host, f"kill -TERM {shlex.quote(pid)} 2>/dev/null || true",
            check=False)
