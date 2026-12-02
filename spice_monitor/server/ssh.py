# SPDX-License-Identifier: AGPL-3.0-or-later

"""The monitor's own SSH identity for Slurm controllers.

A Slurm project can point at a login node the monitor reaches over ssh. Rather
than borrowing the operator's key, the server keeps one ed25519 keypair under
its data directory, shows the public half in Admin Settings and uses the private
half for every cluster command. The key is generated on first use; rotating it
replaces both files, so hosts that still list the old public key stop accepting
the monitor until the new one is installed.
"""
from __future__ import annotations

import os
import shutil
import subprocess

KEY_NAME = "id_ed25519"
LOGIN_TIMEOUT = 8


def ssh_dir(data_dir: str) -> str:
    return os.path.join(data_dir, "ssh")


def key_path(data_dir: str) -> str:
    return os.path.join(ssh_dir(data_dir), KEY_NAME)


def _ssh_error(host: str) -> str:
    if not host:
        return "enter user@login-host"
    if host.startswith("-") or any(ch.isspace() for ch in host):
        return "the host must look like user@login-host"
    return ""


def ensure_keypair(data_dir: str) -> str:
    """Create the keypair if it is missing and return the private key path."""
    private = key_path(data_dir)
    public = private + ".pub"
    if os.path.isfile(private) and os.path.isfile(public):
        return private
    os.makedirs(ssh_dir(data_dir), exist_ok=True)
    keygen = shutil.which("ssh-keygen")
    if not keygen:
        raise RuntimeError("ssh-keygen is not installed on this host")
    subprocess.run(
        [keygen, "-q", "-t", "ed25519", "-N", "", "-C", "spice-monitor",
         "-f", private],
        check=True, capture_output=True, text=True)
    os.chmod(private, 0o600)
    return private


def public_key(data_dir: str) -> str:
    ensure_keypair(data_dir)
    with open(key_path(data_dir) + ".pub", encoding="utf-8") as handle:
        return handle.read().strip()


def rotate(data_dir: str) -> str:
    """Replace the keypair and return the new public key."""
    for suffix in ("", ".pub"):
        try:
            os.remove(key_path(data_dir) + suffix)
        except FileNotFoundError:
            pass
    return public_key(data_dir)


def check_login(host: str, data_dir: str, timeout: int = LOGIN_TIMEOUT) -> dict:
    """Try `ssh <host> true` with the monitor key, in batch mode.

    `accept-new` records the host key on the first successful contact and
    refuses a changed one afterwards, which is the right trade for a login node
    the administrator is configuring right now.
    """
    host = (host or "").strip()
    problem = _ssh_error(host)
    if problem:
        return {"ok": False, "detail": problem}
    ssh = shutil.which("ssh")
    if not ssh:
        return {"ok": False, "detail": "ssh is not installed on this host"}
    try:
        private = ensure_keypair(data_dir)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        return {"ok": False, "detail": f"could not prepare the key: {exc}"}

    known_hosts = os.path.join(ssh_dir(data_dir), "known_hosts")
    argv = [
        ssh, "-i", private,
        "-o", "BatchMode=yes",
        "-o", f"ConnectTimeout={int(timeout)}",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", f"UserKnownHostsFile={known_hosts}",
        host, "true",
    ]
    try:
        proc = subprocess.run(argv, text=True, capture_output=True,
                              timeout=timeout + 5)
    except subprocess.TimeoutExpired:
        return {"ok": False, "detail": f"{host} did not answer within {timeout}s"}
    if proc.returncode == 0:
        return {"ok": True, "detail": f"logged in to {host}"}
    text = (proc.stderr or proc.stdout or "").strip()
    return {"ok": False, "detail": text[:600] or f"ssh exited {proc.returncode}"}