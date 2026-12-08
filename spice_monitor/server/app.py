# SPDX-License-Identifier: AGPL-3.0-or-later

"""FastAPI application: API routes plus the built SvelteKit frontend.

The frontend is built elsewhere (bun) and copied next to this package or
pointed at with `SPICE_MONITOR_FRONTEND`. The server never runs node.

Background work (the directory watcher, job runners, graph runners) is made
of asyncio tasks owned by the application. One process owns one database, and
every task opens its own session per unit of work, so nothing waits on a
connection another task holds.
"""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from ..adapters import plugins
from ..sources import SourceManager
from ..store.db import init_sync
from . import api, scim, ssh

FRONTEND_ENV = "SPICE_MONITOR_FRONTEND"


def default_frontend_dir() -> str:
    if os.environ.get(FRONTEND_ENV):
        return os.environ[FRONTEND_ENV]
    root = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    return os.path.join(root, "frontend", "build")


def create_app(db_path: str, frontend_dir: str | None = None,
               watch: bool = True, interval: float = 15.0,
               poll_seconds: int = 120) -> FastAPI:
    init_sync(db_path)
    frontend = frontend_dir or default_frontend_dir()
    data_dir = os.path.dirname(os.path.abspath(db_path))
    plugins.configure(os.path.join(data_dir, "plugins", "adapters"))
    # Cluster commands authenticate with the monitor's own key, not the
    # operator's. It lives beside the database so a backup carries it.
    os.environ.setdefault("SPICE_MONITOR_SSH_KEY", ssh.key_path(data_dir))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        tasks: list[asyncio.Task] = []
        manager = app.state.source_manager
        if manager is not None:
            tasks.append(asyncio.create_task(manager.run_forever(),
                                             name="source-watcher"))
        await _resume_graph_runs(app)
        await _resume_exec_jobs(app)
        from ..exec.git_workspace import reset_interrupted
        await reset_interrupted(app.state.db_path)
        from ..exec.flow.cron import CronScheduler
        from ..exec.health import HealthScheduler
        from ..exec.refill import RefillScheduler

        async def start_refill_job(conn, project, spec):
            return await api.start_job(app, conn, project, spec)

        tasks.append(asyncio.create_task(
            RefillScheduler(app.state.db_path, start_refill_job).run_forever(),
            name="refill-scheduler"))
        tasks.append(asyncio.create_task(
            HealthScheduler(app.state.db_path).run_forever(),
            name="health-scheduler"))
        tasks.append(asyncio.create_task(
            CronScheduler(app.state.db_path).run_forever(),
            name="cron-scheduler"))
        mcp_cm = None
        if getattr(app.state, "mcp_server", None) is not None:
            mcp_cm = app.state.mcp_server.session_manager.run()
            await mcp_cm.__aenter__()
        try:
            yield
        finally:
            if mcp_cm is not None:
                await mcp_cm.__aexit__(None, None, None)
            if manager is not None:
                manager.stop()
            tasks += list(app.state.runner_tasks.values())
            tasks += list(app.state.graph_tasks.values())
            tasks += list(app.state.git_tasks.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(title="SPICE Training Monitor", version="0.1.0",
                  docs_url="/api/docs", openapi_url="/api/openapi.json",
                  lifespan=lifespan)
    # The dashboard is usually reached over a slow tailnet link; compressing
    # the JS bundles and metric payloads cuts the bytes by roughly 3-4x.
    app.add_middleware(GZipMiddleware, minimum_size=512)
    app.state.db_path = db_path
    app.state.data_dir = data_dir
    app.state.frontend_dir = frontend
    app.state.login_attempts = {}
    app.state.runners = {}
    app.state.runner_tasks = {}
    app.state.git_tasks = {}
    app.state.graph_runners = {}
    app.state.graph_tasks = {}
    app.state.poll_seconds = poll_seconds
    app.state.source_manager = SourceManager(db_path, interval) if watch else None

    @app.middleware("http")
    async def csrf_guard(request: Request, call_next):
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            path = request.url.path
            if path.startswith("/api/") and not request.headers.get("Authorization"):
                ctype = request.headers.get("content-type", "")
                # The artifact upload and its chunk route take raw bytes so
                # the client stays stdlib-only, and SameSite=Lax already keeps
                # a cross-site form from carrying the session cookie. Skip the
                # content type check for those paths.
                upload = (path.endswith("/artifacts/upload")
                          or "/artifacts/uploads/" in path)
                if not upload and not (ctype.startswith("application/json")
                                       or ctype.startswith("multipart/form-data")):
                    return JSONResponse(
                        {"detail": "mutations must be JSON or use a Bearer token"},
                        status_code=415)
        return await call_next(request)

    app.include_router(api.router)
    from .api import compat
    app.include_router(compat.router)
    app.include_router(scim.router)
    try:
        from .. import mcp_server
    except ImportError:
        mcp_server = None
    if mcp_server is not None:
        app.state.mcp_server = mcp_server.server
        app.mount("/mcp", mcp_server.mount_remote(app))
    else:
        app.state.mcp_server = None

    @app.get("/api/v1/health")
    async def health():
        return {"ok": True, "service": "spice-monitor"}

    @app.get("/api/v1/meta")
    async def meta():
        return {"name": "SPICE Training Monitor", "version": "0.1.0",
                "frontend": os.path.isdir(frontend)}

    index = os.path.join(frontend, "index.html")
    assets = os.path.join(frontend, "_app")
    if os.path.isdir(assets):
        app.mount("/_app", StaticFiles(directory=assets), name="assets")

    @app.get("/{path:path}")
    async def spa(path: str):
        if path.startswith("api/"):
            return JSONResponse({"detail": "not found"}, status_code=404)
        candidate = os.path.join(frontend, path)
        # The filesystem probe runs in the default threadpool, so a slow
        # network mount cannot stall the loop.
        exists = await asyncio.to_thread(os.path.isfile, candidate)
        if path and exists and os.path.abspath(
                candidate).startswith(os.path.abspath(frontend)):
            return FileResponse(candidate)
        if await asyncio.to_thread(os.path.isfile, index):
            return FileResponse(index, headers={"Cache-Control": "no-store"})
        return JSONResponse(
            {"detail": "frontend not built; run `bun run build` in frontend/"},
            status_code=503)

    return app


def create_ingest_app(db_path: str) -> FastAPI:
    """A second app with only the write endpoints, for a public port.

    Kernels authenticate with a Bearer token. No session cookie is accepted
    here and no read route exists, so exposing this port cannot leak data.
    """
    import time

    from ..auth import rbac, sessions
    from ..store import metrics, runs as runs_store
    from ..store import sweeps as sweeps_store
    from ..store import users as users_store
    from ..store.db import connect

    init_sync(db_path)
    app = FastAPI(title="SPICE Training Monitor ingest")

    async def who(request: Request):
        header = request.headers.get("Authorization", "")
        if not header.lower().startswith("bearer "):
            raise HTTPException(401, "bearer token required")
        async with connect(db_path) as conn:
            row = await sessions.token_row(conn, header[7:].strip())
            if row is None:
                raise HTTPException(401, "bad token")
            user = await users_store.get(conn, row["user_id"])
            if user is not None and user["disabled"]:
                raise HTTPException(401, "bad token")
            principal = rbac.Principal(
                user_id=row["user_id"],
                is_admin=bool(user and user["is_admin"]),
                scopes=set(row["scopes"]),
                token_project=row["project_id"])
            pid = request.path_params["pid"]
            project = await api._project(conn, principal, pid, "ingest")
        return principal, project

    @app.post("/ingest/{pid}/metrics", status_code=204)
    async def ingest(pid: str, body: api.IngestIn, request: Request,
                     who_=Depends(who)):
        async with connect(db_path) as conn:
            run_id = await runs_store.upsert(conn, pid, body.run,
                                             name=body.run.upper())
            now = time.time()
            counts = await metrics.counts_for(
                conn, run_id, [(p.key, p.step) for p in body.points])
            points = []
            for p in body.points:
                attempt = p.attempt
                if attempt is None:
                    attempt = counts.get((p.key, p.step), 0)
                    counts[(p.key, p.step)] = attempt + 1
                points.append((p.key, p.step, attempt, p.value, p.wall or now))
            await metrics.log_points(conn, run_id, points)
            await runs_store.touch(conn, run_id)
            await conn.commit()

    @app.post("/ingest/{pid}/media", status_code=201)
    async def media_upload(pid: str, request: Request, run: str,
                           key: str = "figure", step: float = 0.0,
                           who_=Depends(who)):
        from ..store import blobs, media as media_store

        data = await request.body()
        if not data:
            raise HTTPException(400, "empty body")
        if len(data) > api.MEDIA_MAX_BYTES:
            raise HTTPException(413, "media is too large")
        mime = (request.headers.get("content-type") or "application/octet-stream")
        mime = mime.split(";")[0].strip().lower() or "application/octet-stream"
        async with connect(db_path) as conn:
            run_id = await runs_store.upsert(conn, pid, run, name=run.upper())
            sha = await asyncio.to_thread(blobs.put, blobs.root_for(db_path),
                                          data)
            media_id = await media_store.log(conn, run_id, key, float(step),
                                             mime, sha, len(data))
            await runs_store.touch(conn, run_id)
            await conn.commit()
        return {"id": media_id, "key": key, "step": float(step), "sha256": sha,
                "size": len(data), "mime": mime}

    @app.post("/ingest/{pid}/heartbeat", status_code=204)
    async def heartbeat(pid: str, body: api.HeartbeatIn, request: Request,
                        who_=Depends(who)):
        async with connect(db_path) as conn:
            run_id = await runs_store.upsert(conn, pid, body.run,
                                             name=body.run.upper())
            await runs_store.update_summary(conn, run_id, body.data)
            await runs_store.touch(conn, run_id)
            # A live objective is the only chance to stop a losing trial
            # before it burns the rest of its budget.
            await sweeps_store.maybe_prune_run(conn, run_id)
            await conn.commit()

    @app.get("/{path:path}")
    async def nothing(path: str):
        return JSONResponse({"detail": "not found"}, status_code=404)

    return app


async def _resume_exec_jobs(app) -> None:
    """Restart the runner of every job the previous process left active.

    A job row is the durable half of the refill loop; the asyncio task that
    drives it is not. Without this, a deploy would leave the row `running`
    forever and the refill scheduler, seeing an active job, would never start
    another one.
    """
    from sqlalchemy import select

    from ..store import jobs as jobs_store
    from ..store import projects as projects_store
    from ..store.db import connect
    from ..store.models import ExecJob
    from ..exec.refill import decode_config

    async with connect(app.state.db_path) as conn:
        job_ids = (await conn.execute(
            select(ExecJob.id).where(ExecJob.state.in_(jobs_store.ACTIVE))
        )).scalars().all()
    for job_id in job_ids:
        async with connect(app.state.db_path) as conn:
            job = await jobs_store.get(conn, job_id)
            project = (await projects_store.get(conn, job["project_id"])
                       if job else None)
            if project is None or project["archived"]:
                await jobs_store.set_state(
                    conn, job_id, "failed", "project is archived or missing")
                await conn.commit()
                continue
            project = {**project,
                       "config": decode_config(project.get("config"))}
            try:
                await api._start_runner(app, conn, project, job_id)
            except Exception as exc:  # noqa: BLE001 - surface it on the job
                await jobs_store.set_state(
                    conn, job_id, "failed", f"could not resume: {exc}")
                await conn.commit()


async def _resume_graph_runs(app) -> None:
    """Pick up graph runs that were mid-flight when the process stopped.

    Only one process may own a database, so nothing else can be running
    these. Terminal nodes stay terminal; a node left running is retried, and
    a session node whose job lost its task fails instead of resubmitting.
    """
    from ..exec.graph.runtime import GraphRunner
    from ..store.db import connect
    from ..store.models import GraphRun

    from sqlalchemy import select

    async with connect(app.state.db_path) as conn:
        run_ids = (await conn.execute(
            select(GraphRun.id).where(GraphRun.status == "running")
        )).scalars().all()
    for run_id in run_ids:
        runner = GraphRunner(app.state.db_path, run_id,
                             poll_seconds=int(app.state.poll_seconds),
                             logger=lambda message: None)
        api._track_task(app, run_id, runner)