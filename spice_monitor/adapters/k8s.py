# SPDX-License-Identifier: AGPL-3.0-or-later

"""Kubernetes batch/v1 Job adapter.

Uses `kubectl` so no extra client library is required on the monitor host.
Each `push()` creates a `batch/v1 Job` with optional GPU requests and PVC
mount, returning `<namespace>/<job-name>`.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import shutil
import subprocess

from .base import AdapterError, JobSpec

_DNS_LABEL = re.compile(r"[^a-z0-9-]+")


def _safe_name(run_key: str) -> str:
    stem = _DNS_LABEL.sub("-", (run_key or "run").lower()).strip("-")[:36]
    return f"spice-{stem or 'run'}-{secrets.token_hex(3)}"


class K8sAdapter:
    name = "k8s"
    capabilities = frozenset({"push", "status", "logs", "cancel"})

    def __init__(self, namespace: str = "default", image: str = "",
                 command: str = "", gpus: int = 1, cpu: str = "",
                 memory: str = "", pvc_name: str = "",
                 mount_path: str = "/workspace", kubeconfig: str = "",
                 kubectl: str = "kubectl", runner=None):
        self.namespace = namespace or "default"
        self.image = image
        self.command = command
        self.gpus = max(0, int(gpus or 0))
        self.cpu = cpu
        self.memory = memory
        self.pvc_name = pvc_name
        self.mount_path = mount_path or "/workspace"
        self.kubeconfig = kubeconfig
        self.kubectl = kubectl
        self._runner = runner or subprocess.run

    def _kubectl(self, args: list[str], *, input_text: str | None = None,
                 check: bool = True):
        argv = [self.kubectl]
        if self.kubeconfig:
            argv += ["--kubeconfig", self.kubeconfig]
        argv += ["-n", self.namespace, *args]
        proc = self._runner(argv, input=input_text, text=True,
                            capture_output=True)
        if check and proc.returncode != 0:
            raise AdapterError(
                f"kubectl failed: {(proc.stdout + proc.stderr).strip()[:600]}")
        return proc

    def probe(self) -> dict:
        if not shutil.which(self.kubectl) and self._runner is subprocess.run:
            return {"ok": False, "error": "kubectl not found on PATH"}
        proc = self._kubectl(["get", "namespace", self.namespace, "-o", "name"],
                             check=False)
        return {"ok": proc.returncode == 0, "namespace": self.namespace,
                "detail": (proc.stdout or proc.stderr).strip()[:200]}

    def build_manifest(self, job_name: str, spec: JobSpec) -> dict:
        image = (spec.extra.get("image") or self.image).strip()
        cmd = (spec.extra.get("command") or self.command).strip()
        if not image or not cmd:
            raise AdapterError("k8s adapter requires image and command")
        env = [
            {"name": "SPICE_RUN_KEY", "value": str(spec.run_key or "")},
            {"name": "SPICE_MAX_STEPS", "value": str(spec.max_steps)},
            {"name": "SPICE_MAX_HOURS", "value": str(spec.max_hours)},
        ]
        if spec.env:
            for k, v in spec.env.items():
                env.append({"name": str(k), "value": str(v)})
        limits: dict[str, str] = {}
        if self.gpus > 0:
            limits["nvidia.com/gpu"] = str(self.gpus)
        if self.cpu:
            limits["cpu"] = str(self.cpu)
        if self.memory:
            limits["memory"] = str(self.memory)

        container: dict = {
            "name": "trainer",
            "image": image,
            "command": ["sh", "-c", cmd],
            "env": env,
        }
        if limits:
            container["resources"] = {"limits": limits, "requests": limits}
        pod_spec: dict = {"restartPolicy": "Never", "containers": [container]}
        if self.pvc_name:
            container["volumeMounts"] = [
                {"name": "workspace", "mountPath": self.mount_path}]
            pod_spec["volumes"] = [{
                "name": "workspace",
                "persistentVolumeClaim": {"claimName": self.pvc_name},
            }]
        return {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {
                "name": job_name,
                "namespace": self.namespace,
                "labels": {"app.kubernetes.io/managed-by": "spice-monitor"},
            },
            "spec": {
                "backoffLimit": 0,
                "template": {"spec": pod_spec},
            },
        }

    def push(self, spec: JobSpec) -> str:
        job_name = _safe_name(spec.run_key)
        manifest = self.build_manifest(job_name, spec)
        self._kubectl(["apply", "-f", "-"], input_text=json.dumps(manifest))
        return f"{self.namespace}/{job_name}"

    @staticmethod
    def _split_id(external_id: str) -> tuple[str, str]:
        if "/" in external_id:
            ns, name = external_id.split("/", 1)
            return ns, name
        return "default", external_id

    def status(self, external_id: str = "") -> str:
        ns, name = self._split_id(external_id)
        argv = [self.kubectl]
        if self.kubeconfig:
            argv += ["--kubeconfig", self.kubeconfig]
        argv += ["-n", ns, "get", "job", name, "-o", "json"]
        proc = self._runner(argv, text=True, capture_output=True)
        if proc.returncode != 0:
            return "unknown"
        try:
            data = json.loads(proc.stdout or "{}")
        except ValueError:
            return "unknown"
        st = data.get("status") or {}
        if (st.get("succeeded") or 0) > 0:
            return "complete"
        if (st.get("failed") or 0) > 0:
            return "error"
        if (st.get("active") or 0) > 0:
            return "running"
        return "pending"

    def logs(self, external_id: str = "") -> str:
        ns, name = self._split_id(external_id)
        argv = [self.kubectl]
        if self.kubeconfig:
            argv += ["--kubeconfig", self.kubeconfig]
        argv += ["-n", ns, "logs", f"job/{name}", "--tail=200"]
        proc = self._runner(argv, text=True, capture_output=True)
        return proc.stdout if proc.returncode == 0 else ""

    def output(self, external_id: str, pattern: str, dest: str) -> list[str]:
        return []

    def cancel(self, external_id: str = "") -> None:
        ns, name = self._split_id(external_id)
        argv = [self.kubectl]
        if self.kubeconfig:
            argv += ["--kubeconfig", self.kubeconfig]
        argv += ["-n", ns, "delete", "job", name, "--wait=false"]
        self._runner(argv, text=True, capture_output=True)
