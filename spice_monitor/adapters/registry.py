# SPDX-License-Identifier: AGPL-3.0-or-later

"""Name to adapter, and the form the browser renders to configure one.

Adding a platform means adding a class, one entry in `SCHEMA` and one branch
in `build`. The project wizard reads `SCHEMA` from /api/v1/exec/adapters, so a
new adapter appears in the UI without front-end changes.
"""
from __future__ import annotations

import copy
import os

from . import plugins
from .base import Adapter, AdapterError
from .colab import ColabAdapter
from .k8s import K8sAdapter
from .kaggle import KaggleAdapter
from .local import LocalAdapter
from .slurm import SlurmAdapter
from .ssh_pool import SshPoolAdapter


def _bool(value, default: bool = False) -> bool:
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")

SCHEMA = [
    {"name": "none", "label": "None (watch only)", "fields": []},
    {
        "name": "kaggle",
        "label": "Kaggle kernels",
        "description": "Credentials come from the host's ~/.kaggle, or from "
                       "an account managed under Settings → Compute.",
        "fields": [
            {"name": "account", "label": "Compute account",
             "type": "account", "provider": "kaggle",
             "help": "Leave empty for the default Kaggle account."},
            {"name": "kernel_id", "label": "Kernel id", "required": True,
             "placeholder": "owner/kernel"},
            {"name": "kernel_dir", "label": "Kernel directory pushed on start",
             "placeholder": "/path/to/kernel"},
            {"name": "state_dataset", "label": "State dataset",
             "placeholder": "owner/state-dataset"},
            {"name": "max_hours", "label": "Session budget (hours)",
             "type": "number", "default": 10.5},
            {"name": "proxy", "label": "Proxy for dataset uploads",
             "placeholder": "http://proxy:3128"},
        ],
    },
    {
        "name": "colab",
        "label": "Google Colab runtime",
        "description": "Grabs a runtime through the official Colab API, "
                       "uploads the project tarball and runs the command in "
                       "a kernel. Free accounts get T4s when capacity is "
                       "available; a failed grab is retried by the flow.",
        "fields": [
            {"name": "account", "label": "Compute account",
             "type": "account", "provider": "colab",
             "help": "Leave empty for the default Colab account."},
            {"name": "accelerator", "label": "Accelerator",
             "type": "select", "default": "auto",
             "options": ["auto", "T4", "L4", "A100", "H100", "G4", "CPU",
                         "TPU"],
             "help": "auto tries every eligible GPU in preference order."},
            {"name": "shape", "label": "Shape", "type": "select",
             "default": "", "options": ["", "standard", "highmem"],
             "help": "Empty accepts the shape the spec lists."},
            {"name": "command", "label": "Command", "required": True,
             "placeholder": "python train.py --steps $SPICE_MAX_STEPS",
             "help": "SPICE_RUN_KEY, SPICE_MAX_STEPS and SPICE_MAX_HOURS "
                     "are set in the environment."},
            {"name": "setup", "label": "Setup before the command",
             "placeholder": "pip install -r requirements.txt"},
            {"name": "upload_dir", "label": "Directory to upload",
             "placeholder": "the Git workspace build directory",
             "help": "Empty uses the project's source build directory."},
            {"name": "output_dir", "label": "Remote output directory",
             "default": ".", "help": "Relative to the uploaded directory."},
            {"name": "output_pattern", "label": "Output pattern",
             "placeholder": "*.json"},
            {"name": "grab_minutes", "label": "Grab timeout (minutes)",
             "type": "number", "default": 15},
            {"name": "max_upload_mb", "label": "Upload limit (MiB)",
             "type": "number", "default": 64},
            {"name": "keep_runtime", "label": "Keep the runtime afterwards",
             "type": "bool", "default": "false"},
        ],
    },
    {
        "name": "local",
        "label": "Local process",
        "description": "Starts the command on this host and reads its log.",
        "fields": [
            {"name": "command", "label": "Command", "required": True,
             "placeholder": "python train.py --job job.json"},
            {"name": "cwd", "label": "Working directory",
             "placeholder": "/srv/training"},
            {"name": "log_path", "label": "Log file",
             "placeholder": "local_run.log"},
            {"name": "output_dir", "label": "Output directory",
             "placeholder": "same as working directory"},
        ],
    },
    {
        "name": "slurm",
        "label": "Slurm cluster",
        "description": "sbatch/squeue/sacct/scancel. Leave ssh empty when the "
                       "monitor runs on the cluster's login node.",
        "fields": [
            {"name": "command", "label": "Command (run with sbatch --wrap)",
             "required": True,
             "placeholder": "python train.py --steps 40"},
            {"name": "cwd", "label": "Working directory",
             "placeholder": "/shared/lab/run"},
            {"name": "partition", "label": "Partition", "placeholder": "gpu"},
            {"name": "account", "label": "Account", "placeholder": "lab-gpu"},
            {"name": "time_limit", "label": "Time limit",
             "placeholder": "12:00:00"},
            {"name": "log_path", "label": "Log file template",
             "default": "slurm-%j.out",
             "help": "%j is replaced with the job id."},
            {"name": "output_dir", "label": "Output directory",
             "placeholder": "/shared/lab/run/output"},
            {"name": "ssh_host", "label": "SSH host",
             "placeholder": "user@cluster-login",
             "help": "Drive the controller from this host; files must be "
                     "reachable through it."},
        ],
    },
    {
        "name": "ssh_pool",
        "label": "SSH GPU pool",
        "description": "Distribute jobs across bare-metal GPU hosts over SSH "
                       "by probing free GPUs with nvidia-smi.",
        "fields": [
            {"name": "hosts", "label": "SSH hosts (comma separated)",
             "required": True, "placeholder": "ubuntu@gpu1, ubuntu@gpu2"},
            {"name": "command", "label": "Command", "required": True,
             "placeholder": "python train.py --steps $SPICE_MAX_STEPS"},
            {"name": "cwd", "label": "Working directory",
             "placeholder": "/srv/training"},
            {"name": "gpus_per_job", "label": "GPUs per job",
             "type": "number", "default": 1},
            {"name": "log_dir", "label": "Remote log directory",
             "default": "/tmp/spice-jobs"},
            {"name": "output_dir", "label": "Remote output directory",
             "placeholder": "same as working directory"},
        ],
    },
    {
        "name": "k8s",
        "label": "Kubernetes Job",
        "description": "Launch batch/v1 Jobs on a Kubernetes cluster via kubectl.",
        "fields": [
            {"name": "namespace", "label": "Namespace", "default": "default"},
            {"name": "image", "label": "Container image", "required": True,
             "placeholder": "pytorch/pytorch:2.5.1-cuda12.4-cudnn9-runtime"},
            {"name": "command", "label": "Command", "required": True,
             "placeholder": "python train.py --steps $SPICE_MAX_STEPS"},
            {"name": "gpus", "label": "GPUs", "type": "number", "default": 1},
            {"name": "cpu", "label": "CPU limit", "placeholder": "4"},
            {"name": "memory", "label": "Memory limit", "placeholder": "16Gi"},
            {"name": "pvc_name", "label": "PVC name", "placeholder": "train-data"},
            {"name": "mount_path", "label": "PVC mount path",
             "default": "/workspace"},
        ],
    },
]


def schema() -> list[dict]:
    """Built-in adapters first, then whatever an administrator installed."""
    return copy.deepcopy(SCHEMA) + plugins.usable()


def build(kind: str, config: dict) -> Adapter:
    kind = (kind or "none").lower()
    if kind == "kaggle":
        return KaggleAdapter(
            kernel_id=config.get("kernel_id", ""),
            kernel_dir=config.get("kernel_dir", ""),
            state_dataset=config.get("state_dataset", ""),
            proxy=config.get("proxy", ""),
            kaggle_bin=config.get("kaggle_bin"),
            config_dir=config.get("kaggle_config_dir", ""),
            home=config.get("kaggle_home", ""),
            username=config.get("account_username", ""))
    if kind == "colab":
        return ColabAdapter(
            credentials=config.get("colab_credentials", ""),
            command=config.get("command", ""),
            upload_dir=config.get("upload_dir", ""),
            project_build_dir=config.get("project_build_dir", ""),
            work_dir=config.get("work_dir", "_spice"),
            output_dir=config.get("output_dir", "."),
            output_pattern=config.get("output_pattern", ""),
            accelerator=config.get("accelerator", "auto"),
            shape=config.get("shape", ""),
            grab_minutes=config.get("grab_minutes", 15),
            setup=config.get("setup", ""),
            keep_runtime=_bool(config.get("keep_runtime")),
            max_upload_mb=config.get("max_upload_mb", 64))
    if kind == "local":
        return LocalAdapter(
            command=config.get("command", ""),
            cwd=config.get("cwd", ""),
            log_path=config.get("log_path", ""),
            output_dir=config.get("output_dir", ""))
    if kind == "slurm":
        # A missing key file means nobody has opened Admin → SSH yet; fall back
        # to the host's ssh configuration instead of failing every command.
        identity = config.get("ssh_identity") or os.environ.get(
            "SPICE_MONITOR_SSH_KEY", "")
        if identity and not os.path.isfile(identity):
            identity = ""
        return SlurmAdapter(
            command=config.get("command", ""),
            cwd=config.get("cwd", ""),
            partition=config.get("partition", ""),
            account=config.get("account", ""),
            time_limit=config.get("time_limit", ""),
            log_path=config.get("log_path") or "slurm-%j.out",
            output_dir=config.get("output_dir", ""),
            ssh_host=config.get("ssh_host", ""),
            ssh_identity=identity)
    if kind == "ssh_pool":
        identity = config.get("ssh_identity") or os.environ.get(
            "SPICE_MONITOR_SSH_KEY", "")
        if identity and not os.path.isfile(identity):
            identity = ""
        return SshPoolAdapter(
            hosts=config.get("hosts", ""),
            command=config.get("command", ""),
            cwd=config.get("cwd", ""),
            gpus_per_job=int(config.get("gpus_per_job") or 1),
            log_dir=config.get("log_dir") or "/tmp/spice-jobs",
            output_dir=config.get("output_dir", ""),
            ssh_identity=identity)
    if kind == "k8s":
        return K8sAdapter(
            namespace=config.get("namespace") or "default",
            image=config.get("image", ""),
            command=config.get("command", ""),
            gpus=int(config.get("gpus") if config.get("gpus") is not None else 1),
            cpu=config.get("cpu", ""),
            memory=config.get("memory", ""),
            pvc_name=config.get("pvc_name", ""),
            mount_path=config.get("mount_path") or "/workspace",
            kubeconfig=config.get("kubeconfig", ""))
    custom = plugins.build(kind, config)
    if custom is not None:
        return custom
    if kind in ("none", "", None):
        raise AdapterError("project has no execution adapter configured")
    raise AdapterError(f"unknown adapter {kind!r}")