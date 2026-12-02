# SPDX-License-Identifier: AGPL-3.0-or-later

"""The project board."""
from __future__ import annotations
import time
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...store import runs as runs_store, tasks as tasks_store, users as users_store
from .schemas import TaskIn, TaskPatch
from .access import _project, db, principal

router = APIRouter()

# ------------------------------------------------------------------ board
TASK_STATUSES = ("backlog", "ready", "doing", "review", "done")
TASK_GAP = 1000.0


async def _task(conn, pid: str, task_id: str) -> dict:
    task = await tasks_store.get(conn, pid, task_id)
    if task is None:
        raise HTTPException(404, "task not found")
    return task


@router.get("/projects/{pid}/tasks")
async def project_tasks(pid: str, who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid)
    return {"tasks": await tasks_store.list_tasks(conn, pid)}


@router.post("/projects/{pid}/tasks", status_code=201)
async def create_task(pid: str, body: TaskIn,
                      who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    title = body.title.strip()
    if not title:
        raise HTTPException(400, "a task needs a title")
    status = body.status if body.status in TASK_STATUSES else "backlog"
    if body.assignee_id and await users_store.get(conn,
                                                  body.assignee_id) is None:
        body.assignee_id = None
    if body.run_id:
        run = await runs_store.get(conn, body.run_id)
        if run is None or run["project_id"] != pid:
            body.run_id = None
    tail = await tasks_store.tail(conn, pid, status)
    now = time.time()
    task_id = await tasks_store.create(
        conn, pid, title[:300], body.body[:20000], status,
        max(1, min(3, body.priority)), body.assignee_id, body.run_id,
        tail + TASK_GAP, who.user_id)
    await conn.commit()
    return {"task": await _task(conn, pid, task_id)}


@router.patch("/projects/{pid}/tasks/{task_id}")
async def patch_task(pid: str, task_id: str, body: TaskPatch,
                     who: rbac.Principal = Depends(principal),
                     conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    current = await _task(conn, pid, task_id)
    fields: dict = {}
    if body.title is not None:
        title = body.title.strip()
        if not title:
            raise HTTPException(400, "a task needs a title")
        fields["title"] = title[:300]
    if body.body is not None:
        fields["body"] = body.body[:20000]
    if body.status is not None:
        if body.status not in TASK_STATUSES:
            raise HTTPException(400, "unknown column")
        if body.status != current["status"] and body.position is None:
            # Land at the bottom of the new column unless the caller says where.
            body.position = await tasks_store.tail(conn, pid, body.status) \
                + TASK_GAP
        fields["status"] = body.status
    if body.priority is not None:
        fields["priority"] = max(1, min(3, body.priority))
    if "assignee_id" in body.model_fields_set:
        if body.assignee_id and await users_store.get(conn,
                                                      body.assignee_id) is None:
            body.assignee_id = None
        fields["assignee_id"] = body.assignee_id
    if "run_id" in body.model_fields_set:
        if body.run_id:
            run = await runs_store.get(conn, body.run_id)
            if run is None or run["project_id"] != pid:
                body.run_id = None
        fields["run_id"] = body.run_id
    if body.position is not None:
        fields["position"] = float(body.position)
    if fields:
        await tasks_store.update(conn, pid, task_id, **fields)
        await conn.commit()
    return {"task": await _task(conn, pid, task_id)}


@router.delete("/projects/{pid}/tasks/{task_id}")
async def delete_task(pid: str, task_id: str,
                      who: rbac.Principal = Depends(principal),
                      conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "write")
    await _task(conn, pid, task_id)
    await tasks_store.delete(conn, pid, task_id)
    await conn.commit()
    return {"ok": True}
