# SPDX-License-Identifier: AGPL-3.0-or-later

"""Git-backed project workspaces.

The checkout itself is done by `exec.git_workspace`; this module owns the
HTTP surface and the one background task per project. Starting a sync returns
before the clone finishes, so the Files page can poll the row instead of
holding a request open for a slow repository.
"""
from __future__ import annotations
import asyncio
import logging
import os
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...exec import git_workspace
from .. import ssh
from ...store import audit as audit_store, files as files_store, git as git_store
from .schemas import GitSyncIn
from .access import _project, db, principal

log = logging.getLogger("spice_monitor.git")
router = APIRouter()


def _key_paths(request: Request) -> tuple[str, str]:
    data_dir = request.app.state.data_dir
    return (ssh.key_path(data_dir),
            os.path.join(ssh.ssh_dir(data_dir), "known_hosts"))


@router.get("/projects/{pid}/git")
async def get_project_git(pid: str, request: Request,
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    repo = await git_store.get(conn, pid)
    try:
        public_key = await asyncio.to_thread(
            ssh.public_key, request.app.state.data_dir)
        key_error = ""
    except Exception as exc:  # noqa: BLE001 - a read must still work
        public_key, key_error = "", str(exc)
    return {"repo": repo, "public_key": public_key, "key_error": key_error}


@router.post("/projects/{pid}/git/sync", status_code=202)
async def sync_project_git(pid: str, body: GitSyncIn, request: Request,
                           who: rbac.Principal = Depends(principal),
                           conn: AsyncSession = Depends(db)):
    """Start a clone or fast-forward in the background."""
    await _project(conn, who, pid, "manage")
    try:
        url = git_workspace.repository_url(body.url)
        branch = git_workspace.repository_branch(body.branch)
        directory = git_workspace.repository_directory(body.directory, url)
        git_workspace.ensure_git()
    except git_workspace.SyncError as exc:
        raise HTTPException(400, str(exc)) from exc

    tasks: dict[str, asyncio.Task] = request.app.state.git_tasks
    running = tasks.get(pid)
    if running is not None and not running.done():
        raise HTTPException(409, "a Git sync is already running for this project")

    key_path = known_hosts = ""
    if git_workspace.is_ssh(url):
        key_path, known_hosts = _key_paths(request)
        try:
            await asyncio.to_thread(ssh.ensure_keypair,
                                    request.app.state.data_dir)
        except Exception as exc:  # noqa: BLE001 - report instead of a 500
            raise HTTPException(
                400, f"the monitor could not prepare its SSH key: {exc}") from exc

    repo = await git_store.start(conn, pid, url, branch, directory,
                                 "syncing", who.user_id)
    await audit_store.write(conn, who.user_id, "project.git.sync", pid,
                            {"url": url, "branch": branch,
                             "directory": directory})
    await conn.commit()

    root = files_store.root_for(request.app.state.db_path, pid)
    task = asyncio.create_task(
        git_workspace.sync_project(
            request.app.state.db_path, root, pid, url, branch, directory,
            key_path=key_path, known_hosts=known_hosts),
        name=f"git-sync-{pid}")
    tasks[pid] = task

    def _done(finished: asyncio.Task) -> None:
        if tasks.get(pid) is finished:
            tasks.pop(pid, None)
        try:
            finished.result()
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001 - the task already recorded it
            log.exception("git sync task for %s failed", pid)

    task.add_done_callback(_done)
    return {"repo": repo}


@router.delete("/projects/{pid}/git", status_code=204)
async def forget_project_git(pid: str, request: Request,
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    """Forget the repository link; the checked-out files stay in the workspace."""
    await _project(conn, who, pid, "manage")
    running = request.app.state.git_tasks.get(pid)
    if running is not None and not running.done():
        raise HTTPException(409, "a Git sync is running; wait for it to finish")
    await git_store.delete(conn, pid)
    await audit_store.write(conn, who.user_id, "project.git.forget", pid)
    await conn.commit()
