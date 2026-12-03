# SPDX-License-Identifier: AGPL-3.0-or-later

"""Clone a Git repository into a project workspace.

The workspace is a place for files that belong next to the runs, so Git is a
good fit for code, configs, manifests and small samples. It is not a data
transport: LFS content is skipped and the checkout is capped, because a
monitor host should not silently fill its disk with checkpoints. Large data
belongs in the dataset or artifact registry, which records where it lives.

A clone uses the monitor's own SSH key for `ssh://` and `git@host:path`
repositories; the public half is shown next to the repository form. HTTPS
works for public repositories. Credentials in a URL are refused rather than
stored in the database.

The checkout is deliberately plain: depth 1, one branch, no submodules and
symlinks written as regular files. A pull is fast-forward only and refuses to
run when the workspace has local changes, so a sync never overwrites an edit
someone made in the file manager. Every sync has a timeout and a size cap;
a clone that exceeds either is removed.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
import urllib.parse

from ..store import files as files_store
from ..store import git as git_store
from ..store.db import connect

log = logging.getLogger("spice_monitor.git")

CLONE_TIMEOUT = 300
PULL_TIMEOUT = 180
MAX_BYTES = 1 << 30  # 1 GiB, including .git
MAX_FILES = 200_000

SCP_URL = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[^\s]+$")
BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
BAD_NAME = re.compile(r"[^A-Za-z0-9._-]+")


class SyncError(ValueError):
    """A repository or checkout that cannot be used as requested."""


def repository_url(value: str) -> str:
    """Validate and return a repository URL we are willing to clone."""
    text = (value or "").strip()
    if not text or len(text) > 2000:
        raise SyncError("enter a repository URL")
    if any(ord(char) < 32 or char.isspace() for char in text):
        raise SyncError("the repository URL contains whitespace or control characters")
    if text.lower().startswith("https://"):
        parsed = urllib.parse.urlsplit(text)
        if not parsed.hostname or not parsed.path.strip("/"):
            raise SyncError("the repository URL needs a host and a path")
        if parsed.username or parsed.password:
            raise SyncError(
                "put credentials in the monitor's deploy key, not in the URL")
        return text
    if text.lower().startswith("ssh://"):
        parsed = urllib.parse.urlsplit(text)
        if not parsed.hostname or not parsed.path.strip("/"):
            raise SyncError("the repository URL needs a host and a path")
        if parsed.password:
            raise SyncError(
                "put credentials in the monitor's deploy key, not in the URL")
        return text
    if SCP_URL.match(text):
        return text
    raise SyncError(
        "use an https://, ssh:// or git@host:path repository URL")


def repository_branch(value: str) -> str:
    branch = (value or "").strip()
    if not branch:
        return ""
    if not BRANCH.fullmatch(branch) or ".." in branch \
            or branch.endswith(("/", ".lock")):
        raise SyncError("that branch name is not valid")
    return branch


def is_ssh(url: str) -> bool:
    return url.lower().startswith("ssh://") or bool(SCP_URL.match(url))


def default_directory(url: str) -> str:
    """A safe workspace folder name derived from the repository URL."""
    tail = url.rstrip("/").split("/")[-1].split(":")[-1]
    if tail.endswith(".git"):
        tail = tail[:-4]
    name = BAD_NAME.sub("-", tail).strip(".-")
    return name or "repo"


def repository_directory(value: str, url: str) -> str:
    directory = (value or "").strip() or default_directory(url)
    try:
        clean = files_store.normalize(directory)
    except files_store.PathError as exc:
        raise SyncError(str(exc)) from exc
    if not clean:
        raise SyncError("the destination folder cannot be the workspace root")
    if any(part == ".git" for part in clean.split("/")):
        raise SyncError("the destination cannot be named .git")
    return clean


def ensure_git() -> None:
    if shutil.which("git") is None:
        raise SyncError("git is not installed on the server")


def _run(cmd: list[str], *, cwd: str, env: dict, timeout: int) -> str:
    try:
        proc = subprocess.Popen(
            cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, start_new_session=True)
    except OSError as exc:
        raise SyncError(f"git could not start: {exc}") from exc
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        proc.communicate()
        raise SyncError(f"git timed out after {timeout} seconds") from exc
    if proc.returncode:
        message = (err or out or "git failed").strip()
        raise SyncError(message[-2000:])
    return out


def _env(url: str, key_path: str, known_hosts: str) -> dict:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    # A repository should not turn into an unbounded LFS download.
    env["GIT_LFS_SKIP_SMUDGE"] = "1"
    if is_ssh(url) and key_path:
        command = ["ssh", "-i", shlex.quote(key_path),
                   "-o", "IdentitiesOnly=yes",
                   "-o", "StrictHostKeyChecking=accept-new"]
        if known_hosts:
            command += ["-o", f"UserKnownHostsFile={shlex.quote(known_hosts)}"]
        env["GIT_SSH_COMMAND"] = " ".join(command)
    return env


def _git(args: list[str], *, cwd: str, env: dict, timeout: int) -> str:
    return _run(["git", *args], cwd=cwd, env=env, timeout=timeout)


def _checkout_bytes(path: str) -> tuple[int, int]:
    total = count = 0
    for base, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = [name for name in dirs
                   if not os.path.islink(os.path.join(base, name))]
        for name in files:
            try:
                total += os.path.getsize(os.path.join(base, name))
            except OSError:
                continue
            count += 1
            if total > MAX_BYTES or count > MAX_FILES:
                return total, count
    return total, count


def _check_size(path: str) -> None:
    total, count = _checkout_bytes(path)
    if total > MAX_BYTES:
        raise SyncError(
            f"the checkout is larger than {MAX_BYTES // (1 << 20)} MiB; "
            "keep large data in the dataset or artifact registry")
    if count > MAX_FILES:
        raise SyncError(
            f"the checkout has more than {MAX_FILES} files; "
            "use a smaller repository or keep data in the registry")


def sync_workspace(root: str, url: str, branch: str, directory: str,
                   *, key_path: str = "", known_hosts: str = "") -> dict:
    """Clone or fast-forward one repository into the workspace.

    Runs synchronously, so callers put it on a worker thread. The return
    value is `{action, directory, commit, branch}`.
    """
    ensure_git()
    url = repository_url(url)
    branch = repository_branch(branch)
    directory = repository_directory(directory, url)
    root = os.path.realpath(root)
    target = files_store.resolve(root, directory)
    env = _env(url, key_path, known_hosts)
    git_dir = os.path.join(target, ".git")

    if os.path.exists(target) and not os.path.isdir(target):
        raise SyncError(f"{directory} is a file, not a folder")
    os.makedirs(os.path.dirname(target), exist_ok=True)

    if os.path.isdir(git_dir):
        origin = _git(["-C", target, "remote", "get-url", "origin"],
                      cwd=root, env=env, timeout=15).strip()
        if origin != url:
            raise SyncError(
                f"{directory} is already cloned from {origin}; "
                "choose another folder for this repository")
        current = _git(["-C", target, "rev-parse", "--abbrev-ref", "HEAD"],
                       cwd=root, env=env, timeout=15).strip()
        if branch and current != branch:
            raise SyncError(
                f"{directory} is on branch {current}, not {branch}; "
                "choose another folder or clone that branch there")
        dirty = _git(["-C", target, "status", "--porcelain"],
                     cwd=root, env=env, timeout=30)
        if dirty.strip():
            raise SyncError(
                f"{directory} has local changes; commit or remove them "
                "before syncing")
        before = _git(["-C", target, "rev-parse", "HEAD"],
                      cwd=root, env=env, timeout=15).strip()
        _git(["-C", target, "pull", "--ff-only", "--no-rebase"],
             cwd=root, env=env, timeout=PULL_TIMEOUT)
        after = _git(["-C", target, "rev-parse", "HEAD"],
                     cwd=root, env=env, timeout=15).strip()
        try:
            _check_size(target)
        except SyncError:
            # A fast-forward that brings in too much should not leave the
            # workspace in a state the next pull refuses as dirty.
            _git(["-C", target, "reset", "--hard", before],
                 cwd=root, env=env, timeout=60)
            raise
        return {"action": "pulled" if after != before else "unchanged",
                "directory": directory, "commit": after,
                "branch": current}

    if os.path.isdir(target) and os.listdir(target):
        raise SyncError(f"{directory} is not empty and is not a Git checkout")

    cmd = ["git", "-c", "core.symlinks=false", "clone", "--depth", "1",
           "--single-branch", "--no-recurse-submodules"]
    if branch:
        cmd += ["--branch", branch]
    cmd += ["--", url, target]
    try:
        _run(cmd, cwd=root, env=env, timeout=CLONE_TIMEOUT)
        _git(["-C", target, "config", "core.symlinks", "false"],
             cwd=root, env=env, timeout=15)
        _check_size(target)
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise
    commit = _git(["-C", target, "rev-parse", "HEAD"],
                  cwd=root, env=env, timeout=15).strip()
    current = _git(["-C", target, "rev-parse", "--abbrev-ref", "HEAD"],
                   cwd=root, env=env, timeout=15).strip()
    return {"action": "cloned", "directory": directory, "commit": commit,
            "branch": current}


async def sync_project(db_path: str, root: str, project_id: str, url: str,
                       branch: str, directory: str, *, key_path: str = "",
                       known_hosts: str = "") -> None:
    """Background task: run one sync and record its outcome."""
    try:
        result = await asyncio.to_thread(
            sync_workspace, root, url, branch, directory,
            key_path=key_path, known_hosts=known_hosts)
    except Exception as exc:  # noqa: BLE001 - the row carries the error
        log.warning("git sync for %s failed: %s", project_id, exc)
        async with connect(db_path) as conn:
            await git_store.finish(conn, project_id, "failed", error=str(exc))
            await conn.commit()
        return
    async with connect(db_path) as conn:
        await git_store.finish(conn, project_id, "ready",
                               commit=result["commit"])
        await conn.commit()
    log.info("git sync for %s: %s %s at %s", project_id, result["action"],
             result["directory"], result["commit"][:12])


async def reset_interrupted(db_path: str) -> int:
    """A restarted server has no task behind a running row."""
    async with connect(db_path) as conn:
        changed = await git_store.reset_running(conn)
        await conn.commit()
    if changed:
        log.warning("marked %s interrupted git sync(s) as failed", changed)
    return changed
