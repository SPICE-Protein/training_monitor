# SPDX-License-Identifier: AGPL-3.0-or-later

"""Command line: serve the dashboard, create users and projects, run a job.

Every command except `serve` is a coroutine, so the same session and engine
code the server uses runs here without a second, synchronous database path.
`serve` stays synchronous because uvicorn owns the event loop.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import sys
import threading
import time
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .store import graphs as graphs_store
from .store import jobs as jobs_store
from .store import orgs as orgs_store
from .store import projects as projects_store
from .store import users as users_store
from .store.db import connect, init, row as as_row, rows as as_rows, \
    select_rows
from .store.models import Org, OrgMember, Project


async def _connect(path: str) -> AsyncSession:
    await init(path)
    return connect(path)


def cmd_serve(args) -> int:
    import uvicorn
    from .server.app import create_app, create_ingest_app

    app = create_app(args.db, args.frontend, watch=not args.no_watch,
                     interval=args.interval, poll_seconds=args.poll)
    if args.ingest_port:
        ingest = create_ingest_app(args.db)

        def run_ingest():
            uvicorn.run(ingest, host=args.ingest_host, port=args.ingest_port,
                        log_level="warning")

        threading.Thread(target=run_ingest, daemon=True,
                         name="ingest-server").start()
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return 0


def cmd_mcp(_args) -> int:
    """Serve the monitor's API as MCP tools on stdio."""
    try:
        from . import mcp_server
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.split(".")[0] in ("mcp", "httpx"):
            print("install the MCP extra: pip install -e '.[mcp]'",
                  file=sys.stderr)
            return 1
        raise
    mcp_server.main()
    return 0


async def cmd_user(args) -> int:
    from .auth.passwords import hash_password

    async with await _connect(args.db) as conn:
        if args.user_cmd == "create":
            password = args.password or getpass.getpass("password: ")
            if len(password) < 8:
                print("password must be at least 8 characters", file=sys.stderr)
                return 2
            try:
                await users_store.create(
                    conn, uuid.uuid4().hex, args.email.lower(), args.name,
                    hash_password(password), time.time(),
                    is_admin=int(args.admin))
            except Exception as exc:  # noqa: BLE001
                print(f"cannot create user: {exc}", file=sys.stderr)
                return 1
            await conn.commit()
            print(f"created {args.email}")
        elif args.user_cmd == "passwd":
            password = args.password or getpass.getpass("new password: ")
            user = await users_store.find_by_email(conn, args.email)
            if user is None:
                print("no such user", file=sys.stderr)
                return 1
            await users_store.set_password(conn, user["id"],
                                           hash_password(password))
            await conn.commit()
            print("password updated")
        elif args.user_cmd == "list":
            for user in await users_store.list_users(conn):
                print(f"{user['email']}\t{user['name']}\t"
                      f"admin={user['is_admin']}")
        elif args.user_cmd == "promote":
            user = await users_store.find_by_email(conn, args.email)
            if user is None:
                print("no such user", file=sys.stderr)
                return 1
            await users_store.set_admin(conn, user["id"], True)
            await conn.commit()
            print("promoted")
    return 0


async def cmd_org(args) -> int:
    async with await _connect(args.db) as conn:
        if args.org_cmd == "create":
            org_id = uuid.uuid4().hex
            await orgs_store.create(conn, org_id, args.slug.lower(), args.name,
                                    time.time())
            if args.owner:
                user = await users_store.find_by_email(conn, args.owner)
                if user is None:
                    print("owner email not found", file=sys.stderr)
                    return 1
                await conn.execute(
                    OrgMember.__table__.insert().values(
                        org_id=org_id, user_id=user["id"], role="owner"))
            await conn.commit()
            print(org_id)
        elif args.org_cmd == "list":
            for org in as_rows(await conn.execute(
                    select(Org.id, Org.slug, Org.name).order_by(Org.slug))):
                print(f"{org['id']}\t{org['slug']}\t{org['name']}")
    return 0


async def cmd_project(args) -> int:
    from .exec.flow.defaults import create_defaults

    async with await _connect(args.db) as conn:
        if args.project_cmd == "create":
            org = as_row(await conn.execute(
                select(Org.id).where(Org.slug == args.org.lower())))
            if org is None:
                print("no such org", file=sys.stderr)
                return 1
            config = {}
            if args.config:
                if os.path.isfile(args.config):
                    with open(args.config, encoding="utf-8") as handle:
                        config = json.load(handle)
                else:
                    config = json.loads(args.config)
            pid = uuid.uuid4().hex
            now = time.time()
            await projects_store.create(
                conn, pid, org["id"], args.slug.lower(), args.name, "",
                args.kind, config, None, now)
            await create_defaults(conn, pid, args.kind)
            await conn.commit()
            print(pid)
        elif args.project_cmd == "list":
            for project in as_rows(await conn.execute(
                    select(Project.id, Project.slug, Project.name))):
                print(f"{project['id']}\t{project['slug']}\t"
                      f"{project['name']}")
    return 0


async def cmd_exec(args) -> int:
    from .adapters import registry
    from .exec.drivers import driver_for
    from .exec.executor import JobRunner, load_flows
    from .exec.state_store import for_session
    from .profiles import registry as profiles

    async with await _connect(args.db) as conn:
        project = as_row(await conn.execute(
            select_rows(Project)
            .where((Project.slug == args.project) | (Project.id == args.project))))
        if project is None:
            print("no such project", file=sys.stderr)
            return 1
        config = json.loads(project["config"] or "{}")
        spec = {"targets": args.queue.split(),
                "max_steps": args.max_ep,
                "max_hours": args.max_hours}
        if args.overrides:
            spec["overrides"] = {
                k.strip(): int(v) for k, v in
                (item.split("=") for item in args.overrides.split(","))}
        from .compute import accounts as compute_accounts
        exec_cfg = await compute_accounts.resolve_exec(
            conn, args.db, config.get("adapter", "none"),
            config.get("exec") or {})
        build = (config.get("source") or {}).get("build_dir", "")
        if build:
            exec_cfg["project_build_dir"] = build
        config["exec"] = exec_cfg
        adapter = registry.build(config.get("adapter", "none"), exec_cfg)
        driver_cls = driver_for(profiles.get(project.get("kind")).driver)
        probe = driver_cls(args.db, project["id"], config, spec,
                           adapter=adapter)
        store = for_session(
            adapter, probe.state_dir(),
            os.path.join(build, "state_pkg") if build else "")
        job_id = await jobs_store.create(conn, project["id"], spec)
        await conn.commit()
        flows = await load_flows(conn, project["id"])
    runner = JobRunner(args.db, project["id"], job_id, adapter, store, config,
                       flows, poll_s=args.poll, project_label=project["slug"],
                       profile=project.get("kind") or "")
    await runner.run()
    return 0


async def _project_row(conn, which: str) -> dict | None:
    return as_row(await conn.execute(
        select_rows(Project)
        .where((Project.slug == which) | (Project.id == which))))


async def cmd_graph(args) -> int:
    from .exec.graph import nodes as graph_nodes
    from .exec.graph.runtime import GraphRunner

    async with await _connect(args.db) as conn:
        project = await _project_row(conn, args.project)
        if project is None:
            print("no such project", file=sys.stderr)
            return 1
        if args.graph_cmd == "list":
            for graph in await graphs_store.list_graphs(conn, project["id"]):
                print(f"{graph['id']}\t{graph['name']}\tv{graph['version']}")
            return 0
        if args.graph_cmd == "runs":
            for run in await graphs_store.list_runs(conn, project["id"],
                                                    limit=args.limit):
                print(f"{run['id']}\t{run['graph_id']}\t{run['status']}\t"
                      f"{run['started_at']}")
            return 0
        if args.graph_cmd == "resume":
            run = await graphs_store.get_run(conn, args.id)
            if run is None or run["project_id"] != project["id"]:
                print("no such graph run", file=sys.stderr)
                return 1
            await graphs_store.resume(conn, args.id)
            await conn.commit()
            await GraphRunner(args.db, args.id, logger=print).run()
            finished = await graphs_store.get_run(conn, args.id)
            return 0 if finished and finished["status"] == "succeeded" else 1
        doc = None
        if args.id:
            graph = await graphs_store.get(conn, args.id)
            if graph is None or graph["project_id"] != project["id"]:
                print("no such graph", file=sys.stderr)
                return 1
            doc = graph["doc"]
        else:
            if not args.doc:
                print("give --id or --doc (a file or inline JSON)",
                      file=sys.stderr)
                return 2
            text = args.doc
            if os.path.isfile(text):
                with open(text, encoding="utf-8") as f:
                    text = f.read()
            try:
                doc = json.loads(text)
            except ValueError as exc:
                print(f"graph document is not JSON: {exc}", file=sys.stderr)
                return 2
        problems = graph_nodes.validate(doc)
        if problems:
            print("; ".join(problems), file=sys.stderr)
            return 2
        graph_id = args.id or await graphs_store.create(
            conn, project["id"], args.name, doc)
        graph = await graphs_store.get(conn, graph_id)
        try:
            ctx = json.loads(args.ctx or "{}")
        except ValueError as exc:
            print(f"--ctx is not JSON: {exc}", file=sys.stderr)
            return 2
        run_id = await graphs_store.create_run(conn, graph, "manual", ctx)
        await conn.commit()
        await GraphRunner(args.db, run_id, logger=print).run()
        run = await graphs_store.get_run(conn, run_id)
        print(f"{run['status']}\t{run_id}")
        for node in run["nodes"]:
            print(f"  {node['node_id']}\t{node['state']}\t"
                  f"{node.get('error') or ''}")
        return 0 if run["status"] == "succeeded" else 1


async def cmd_import(args) -> int:
    async with await _connect(args.db) as conn:
        project = as_row(await conn.execute(
            select(Project.id, Project.slug)
            .where((Project.slug == args.project) | (Project.id == args.project))))
        if project is None:
            print("no such project", file=sys.stderr)
            return 1
        try:
            if args.import_cmd == "tensorboard":
                from .sources import tensorboard_import
                out = await tensorboard_import.import_path(
                    conn, project["id"], args.run, args.path)
            elif args.import_cmd == "visualdl":
                from .sources import visualdl_import
                out = await visualdl_import.import_path(
                    conn, project["id"], args.run, args.path)
            elif args.import_cmd == "mlflow":
                from .sources import mlflow_import
                out = await mlflow_import.import_path(conn, project["id"],
                                                      args.path, args.prefix)
            elif args.import_cmd == "wandb":
                from .sources import wandb_import
                out = await wandb_import.import_path(conn, project["id"],
                                                     args.path, args.prefix)
            elif args.import_cmd == "swanlab":
                from .sources import swanlab_import
                out = await swanlab_import.import_path(conn, project["id"],
                                                       args.path, args.prefix)
            else:
                print(f"unknown importer {args.import_cmd}", file=sys.stderr)
                return 2
        except (OSError, ValueError) as exc:
            print(f"import failed: {exc}", file=sys.stderr)
            return 1
        if args.import_cmd in ("mlflow", "wandb", "swanlab"):
            print(f"{out['runs']} runs, {out['points']} points, "
                  f"{out['skipped']} already present")
        else:
            print(f"{out['files']} files, {out['points']} points, "
                  f"{out['skipped']} already present")
        for tag, n in sorted(out["tags"].items()):
            print(f"  {tag}\t{n}")
    return 0


async def cmd_token(args) -> int:
    from .auth import sessions

    async with await _connect(args.db) as conn:
        user = await users_store.find_by_email(conn, args.email)
        if user is None:
            print("no such user", file=sys.stderr)
            return 1
        project_id = None
        if args.project:
            project = as_row(await conn.execute(
                select(Project.id)
                .where((Project.slug == args.project)
                       | (Project.id == args.project))))
            project_id = project["id"] if project else None
        _, plaintext = await sessions.create_token(
            conn, user["id"], args.name, args.scopes.split(","), project_id,
            args.ttl_days * 86400 if args.ttl_days else None)
        await conn.commit()
        print(plaintext)
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="spice-monitor")
    ap.add_argument("--db", default=os.environ.get(
        "SPICE_MONITOR_DB", os.path.join(os.getcwd(), "var", "monitor.db")))
    sub = ap.add_subparsers(dest="cmd", required=True)

    serve = sub.add_parser("serve", help="run the dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument("--frontend", default=None)
    serve.add_argument("--interval", type=float, default=15.0)
    serve.add_argument("--poll", type=int, default=120)
    serve.add_argument("--no-watch", action="store_true")
    serve.add_argument("--ingest-host", default="127.0.0.1")
    serve.add_argument("--ingest-port", type=int, default=0)
    serve.add_argument("--log-level", default="info")
    serve.set_defaults(func=cmd_serve)

    mcp = sub.add_parser("mcp", help="serve the API as MCP tools on stdio")
    mcp.set_defaults(func=cmd_mcp)

    user = sub.add_parser("user", help="manage accounts")
    usub = user.add_subparsers(dest="user_cmd", required=True)
    uc = usub.add_parser("create")
    uc.add_argument("--email", required=True)
    uc.add_argument("--name", default="")
    uc.add_argument("--password", default="")
    uc.add_argument("--admin", action="store_true")
    up = usub.add_parser("passwd")
    up.add_argument("--email", required=True)
    up.add_argument("--password", default="")
    usub.add_parser("list")
    ur = usub.add_parser("promote")
    ur.add_argument("--email", required=True)
    user.set_defaults(func=cmd_user)

    org = sub.add_parser("org", help="manage organisations")
    osub = org.add_subparsers(dest="org_cmd", required=True)
    oc = osub.add_parser("create")
    oc.add_argument("--slug", required=True)
    oc.add_argument("--name", required=True)
    oc.add_argument("--owner", default="")
    osub.add_parser("list")
    org.set_defaults(func=cmd_org)

    project = sub.add_parser("project", help="manage projects")
    psub = project.add_subparsers(dest="project_cmd", required=True)
    pc = psub.add_parser("create")
    pc.add_argument("--org", required=True)
    pc.add_argument("--slug", required=True)
    pc.add_argument("--name", required=True)
    pc.add_argument("--kind", default="generic")
    pc.add_argument("--config", default="")
    psub.add_parser("list")
    project.set_defaults(func=cmd_project)

    ex = sub.add_parser("exec", help="run a queue through the executor")
    ex.add_argument("--project", required=True)
    ex.add_argument("--queue", required=True)
    ex.add_argument("--max-ep", type=int, default=40)
    ex.add_argument("--max-hours", type=float, default=10.5)
    ex.add_argument("--overrides", default="")
    ex.add_argument("--poll", type=int, default=120)
    ex.set_defaults(func=cmd_exec)

    graph = sub.add_parser("graph", help="run and inspect run DAGs")
    graph.add_argument("graph_cmd", choices=["run", "list", "runs", "resume"])
    graph.add_argument("--project", required=True)
    graph.add_argument("--id", default="", help="saved graph id or graph run id")
    graph.add_argument("--name", default="CLI graph")
    graph.add_argument("--doc", default="", help="graph document: path or JSON")
    graph.add_argument("--ctx", default="{}")
    graph.add_argument("--limit", type=int, default=20)
    graph.set_defaults(func=cmd_graph)

    imp = sub.add_parser("import", help="import metrics from another format")
    isub = imp.add_subparsers(dest="import_cmd", required=True)
    tb = isub.add_parser("tensorboard", help="read events.out.tfevents* scalars")
    tb.add_argument("--project", required=True)
    tb.add_argument("--run", required=True)
    tb.add_argument("--path", required=True,
                    help="an event file or a directory to walk")
    vdl = isub.add_parser("visualdl",
                          help="read vdlrecords.*.log scalars")
    vdl.add_argument("--project", required=True)
    vdl.add_argument("--run", required=True)
    vdl.add_argument("--path", required=True,
                     help="a log file or a directory to walk")
    mf = isub.add_parser("mlflow", help="read an MLflow JSON dump or mlruns dir")
    mf.add_argument("--project", required=True)
    mf.add_argument("--path", required=True)
    mf.add_argument("--prefix", default="", help="prefix added to every run key")
    for label, hint in (("wandb", "a JSON export or wandb run directory"),
                        ("swanlab", "a JSON export or SwanLab CSV directory")):
        parser = isub.add_parser(label, help=f"read {hint}")
        parser.add_argument("--project", required=True)
        parser.add_argument("--path", required=True)
        parser.add_argument("--prefix", default="")
    imp.set_defaults(func=cmd_import)

    tok = sub.add_parser("token", help="create an API token")
    tok.add_argument("--email", required=True)
    tok.add_argument("--name", default="cli")
    tok.add_argument("--scopes", default="read,write,ingest,exec")
    tok.add_argument("--project", default="")
    tok.add_argument("--ttl-days", type=int, default=0)
    tok.set_defaults(func=cmd_token)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    # `serve` and `mcp` own their event loop (uvicorn, the MCP stdio runtime);
    # every other command is a coroutine the same asyncio.run can drive.
    result = args.func(args)
    if asyncio.iscoroutine(result):
        return asyncio.run(result)
    return result


if __name__ == "__main__":
    raise SystemExit(main())