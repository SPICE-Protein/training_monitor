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
from .kaggle import KaggleAdapter
from .local import LocalAdapter
from .slurm import SlurmAdapter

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
    custom = plugins.build(kind, config)
    if custom is not None:
        return custom
    if kind in ("none", "", None):
        raise AdapterError("project has no execution adapter configured")
    raise AdapterError(f"unknown adapter {kind!r}")