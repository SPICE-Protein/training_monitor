# SPDX-License-Identifier: AGPL-3.0-or-later

"""The monitor's own SSH identity for Slurm controllers.

A Slurm project can point at a login node the monitor reaches over ssh. Rather
than borrowing the operator's key, the server keeps one ed25519 keypair under
its data directory, shows the public half in Admin Settings and uses the private
half for every cluster command. The key is generated on first use; rotating it
replaces both files, so hosts that still list the old public key stop accepting
the monitor until the new one is installed.

The key can also move in either direction. `install_public_key` appends the
monitor's public half to the login node's `authorized_keys`; `fetch_private_key`
copies a key that already lives on the login node into the monitor. Both use a
one-off password or bootstrap private key for the first contact, because a fresh
monitor has no credential the cluster trusts yet.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile

KEY_NAME = "id_ed25519"
ORIGIN_NAME = "origin"
LOGIN_TIMEOUT = 8
EXCHANGE_TIMEOUT = 20


def ssh_dir(data_dir: str) -> str:
    return os.path.join(data_dir, "ssh")


def key_path(data_dir: str) -> str:
    return os.path.join(ssh_dir(data_dir), KEY_NAME)


def _origin_path(data_dir: str) -> str:
    return os.path.join(ssh_dir(data_dir), ORIGIN_NAME)


def _ssh_error(host: str) -> str:
    if not host:
        return "enter user@login-host"
    if host.startswith("-") or any(ch.isspace() for ch in host):
        return "the host must look like user@login-host"
    return ""


def _keygen() -> str:
    keygen = shutil.which("ssh-keygen")
    if not keygen:
        raise RuntimeError("ssh-keygen is not installed on this host")
    return keygen


def _key_material(line: str) -> str:
    """The algorithm and base64 half of a public key, without its comment."""
    return " ".join((line or "").split()[:2])


def derive_public(private_path: str) -> str:
    """Read a private key and return its public half.

    `-P ""` keeps ssh-keygen from prompting, so an encrypted key fails here
    instead of hanging the request.
    """
    proc = subprocess.run(
        [_keygen(), "-y", "-P", "", "-f", private_path],
        text=True, capture_output=True)
    if proc.returncode != 0:
        text = (proc.stderr or proc.stdout or "").strip()
        if "passphrase" in text.lower():
            raise ValueError(
                "the key is passphrase-protected; remove the passphrase "
                "before importing it")
        raise ValueError(text[:400] or "ssh-keygen could not read the key")
    public = (proc.stdout or "").strip()
    if not public:
        raise ValueError("ssh-keygen returned no public key")
    return public


def origin(data_dir: str) -> str:
    """Whether the current key was generated here or imported from a cluster."""
    try:
        with open(_origin_path(data_dir), encoding="utf-8") as handle:
            value = handle.read().strip()
    except FileNotFoundError:
        return "generated"
    return value or "generated"


def _set_origin(data_dir: str, value: str) -> None:
    os.makedirs(ssh_dir(data_dir), exist_ok=True)
    with open(_origin_path(data_dir), "w", encoding="utf-8") as handle:
        handle.write(value + "\n")


def _write_public(private_path: str) -> str:
    public = derive_public(private_path)
    with open(private_path + ".pub", "w", encoding="utf-8") as handle:
        handle.write(public + "\n")
    os.chmod(private_path + ".pub", 0o644)
    return public


def ensure_keypair(data_dir: str) -> str:
    """Create the keypair if it is missing and return the private key path."""
    private = key_path(data_dir)
    if os.path.isfile(private):
        if not os.path.isfile(private + ".pub"):
            _write_public(private)
        return private
    os.makedirs(ssh_dir(data_dir), exist_ok=True)
    os.chmod(ssh_dir(data_dir), 0o700)
    subprocess.run(
        [_keygen(), "-q", "-t", "ed25519", "-N", "", "-C", "spice-monitor",
         "-f", private],
        check=True, capture_output=True, text=True)
    os.chmod(private, 0o600)
    _write_public(private)
    _set_origin(data_dir, "generated")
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


def import_private_key(data_dir: str, private_key: str,
                       public_key_text: str = "") -> str:
    """Store an existing private key as the monitor key and return its public half.

    The key is validated with ssh-keygen before it replaces the current pair.
    An optional public half is compared so a mismatched paste is rejected rather
    than leaving the monitor with a key that cannot authenticate.
    """
    text = (private_key or "").strip()
    if not text:
        raise ValueError("paste the private key first")
    if "PRIVATE KEY" not in text:
        raise ValueError("that does not look like an OpenSSH or PEM private key")
    os.makedirs(ssh_dir(data_dir), exist_ok=True)
    os.chmod(ssh_dir(data_dir), 0o700)

    private = key_path(data_dir)
    fd, draft = tempfile.mkstemp(dir=ssh_dir(data_dir), prefix=".import-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text.rstrip("\n") + "\n")
        os.chmod(draft, 0o600)
        derived = derive_public(draft)
        expected = (public_key_text or "").strip()
        if expected and _key_material(expected) != _key_material(derived):
            raise ValueError("the public key does not match the private key")
        os.replace(draft, private)
    finally:
        try:
            os.remove(draft)
        except FileNotFoundError:
            pass

    with open(private + ".pub", "w", encoding="utf-8") as handle:
        handle.write(derived + "\n")
    os.chmod(private + ".pub", 0o644)
    _set_origin(data_dir, "imported")
    return derived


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


# --------------------------------------------------------- key exchange
def _temp_key(data_dir: str, text: str) -> str:
    fd, path = tempfile.mkstemp(dir=ssh_dir(data_dir), prefix=".bootstrap-")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text.strip() + "\n")
    os.chmod(path, 0o600)
    return path


def _askpass_script(data_dir: str) -> str:
    fd, path = tempfile.mkstemp(dir=ssh_dir(data_dir), prefix=".askpass-")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write('#!/bin/sh\nprintf \'%s\\n\' "$SPICE_MONITOR_SSH_PASSWORD"\n')
    os.chmod(path, 0o700)
    return path


def _run_remote(host: str, data_dir: str, remote: str, *, identity: str = "",
                password: str = "", timeout: int = EXCHANGE_TIMEOUT):
    """Run one command on the login node, returning (process, error).

    Authentication is either the monitor key, a one-off bootstrap private key,
    a password fed through SSH_ASKPASS, or a combination. The password never
    appears in argv; it reaches the helper through the environment.
    """
    host = (host or "").strip()
    problem = _ssh_error(host)
    if problem:
        return None, problem
    ssh = shutil.which("ssh")
    if not ssh:
        return None, "ssh is not installed on this host"
    os.makedirs(ssh_dir(data_dir), exist_ok=True)
    os.chmod(ssh_dir(data_dir), 0o700)

    bootstrap = askpass = None
    try:
        if identity.strip():
            bootstrap = _temp_key(data_dir, identity)
            identity_path = bootstrap
        else:
            try:
                identity_path = ensure_keypair(data_dir)
            except (OSError, RuntimeError, subprocess.CalledProcessError):
                identity_path = None

        argv = [
            ssh,
            "-o", f"ConnectTimeout={int(timeout)}",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"UserKnownHostsFile={os.path.join(ssh_dir(data_dir), 'known_hosts')}",
        ]
        if identity_path:
            argv += ["-i", identity_path]
        env = os.environ.copy()
        if password:
            askpass = _askpass_script(data_dir)
            env["SPICE_MONITOR_SSH_PASSWORD"] = password
            env["SSH_ASKPASS"] = askpass
            env["SSH_ASKPASS_REQUIRE"] = "force"
            env.setdefault("DISPLAY", "spice-monitor:0")
            argv += ["-o", "BatchMode=no", "-o", "NumberOfPasswordPrompts=1"]
        else:
            argv += ["-o", "BatchMode=yes"]
        argv += [host, remote]

        try:
            proc = subprocess.run(argv, text=True, capture_output=True,
                                  timeout=timeout + 5, env=env)
        except subprocess.TimeoutExpired:
            return None, f"{host} did not answer within {timeout}s"
        return proc, ""
    finally:
        for path in (bootstrap, askpass):
            if path:
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass


def _detail(proc) -> str:
    return ((proc.stderr or proc.stdout or "").strip()[:600]
            or f"ssh exited {proc.returncode}")


def install_public_key(host: str, data_dir: str, *, identity: str = "",
                       password: str = "",
                       timeout: int = EXCHANGE_TIMEOUT) -> dict:
    """Append the monitor's public key to the login node's authorized_keys.

    `grep -qxF` makes a repeated install a no-op instead of stacking duplicate
    lines. The one-off credential is only used for this request.
    """
    try:
        public = public_key(data_dir)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        return {"ok": False, "detail": f"could not prepare the key: {exc}"}
    quoted = shlex.quote(public)
    inner = (
        "umask 077; mkdir -p ~/.ssh; touch ~/.ssh/authorized_keys; "
        f"grep -qxF {quoted} ~/.ssh/authorized_keys || "
        f"printf '%s\\n' {quoted} >> ~/.ssh/authorized_keys"
    )
    proc, error = _run_remote(host, data_dir, "sh -lc " + shlex.quote(inner),
                              identity=identity, password=password,
                              timeout=timeout)
    if error:
        return {"ok": False, "detail": error}
    if proc.returncode != 0:
        return {"ok": False, "detail": _detail(proc)}
    return {"ok": True, "public_key": public,
            "detail": f"installed the monitor key on {host}"}


def _cat_command(remote_path: str) -> str:
    path = (remote_path or "").strip() or "~/.ssh/id_ed25519"
    if "\x00" in path or "\n" in path:
        raise ValueError("the remote key path contains a control character")
    if path.startswith("~/"):
        return 'cat "$HOME"/' + shlex.quote(path[2:])
    return "cat -- " + shlex.quote(path)


def fetch_private_key(host: str, data_dir: str,
                      remote_path: str = "~/.ssh/id_ed25519", *,
                      identity: str = "", password: str = "",
                      timeout: int = EXCHANGE_TIMEOUT) -> dict:
    """Copy a private key from the login node into the monitor.

    The key is validated by `import_private_key`, so a truncated download or a
    passphrase-protected key is rejected before it replaces the current pair.
    """
    try:
        remote = "sh -lc " + shlex.quote(_cat_command(remote_path))
    except ValueError as exc:
        return {"ok": False, "detail": str(exc)}
    proc, error = _run_remote(host, data_dir, remote, identity=identity,
                              password=password, timeout=timeout)
    if error:
        return {"ok": False, "detail": error}
    if proc.returncode != 0:
        return {"ok": False, "detail": _detail(proc)}
    text = (proc.stdout or "").strip()
    if "PRIVATE KEY" not in text:
        return {"ok": False,
                "detail": f"{remote_path} on {host} did not contain a private key"}
    try:
        public = import_private_key(data_dir, text)
    except ValueError as exc:
        return {"ok": False, "detail": str(exc)}
    return {"ok": True, "public_key": public,
            "detail": f"imported {remote_path} from {host}"}
