# SPDX-License-Identifier: AGPL-3.0-or-later

"""Registry entries and the input/output lineage between runs and artifacts.

A registry entry is one version of a named artifact inside a project. The
bytes may live anywhere (`uri`), including the content-addressed blob store
for uploads. Versions are per name and assigned on insert, so the same name
seen twice becomes v1 and v2 rather than an overwrite.

Lineage is the links table: a run consumes inputs and produces outputs. The
lineage query walks that graph in both directions with a depth and node
budget, because a long training campaign eventually touches hundreds of
artifacts and a view without a budget would fetch all of them.
"""
from __future__ import annotations

import json
import re
import time
import uuid

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import row as as_row, rows as as_rows, select_rows
from .models import Artifact, ArtifactAlias, ArtifactLink, ArtifactStage, Run

KINDS = ("file", "model", "dataset", "figure", "checkpoint", "report")
ROLES = ("input", "output")
STAGES = ("candidate", "staging", "production", "archived")
ALIAS = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _decode(item: dict | None) -> dict | None:
    if item is None:
        return None
    try:
        item["meta"] = json.loads(item.get("meta") or "{}")
    except ValueError:
        item["meta"] = {}
    return item


async def next_version(conn, project_id: str, name: str) -> int:
    top = (await conn.execute(
        select(func.max(Artifact.version)).where(
            Artifact.project_id == project_id, Artifact.name == name))).scalar()
    return int(top or 0) + 1


async def register(conn, project_id: str, name: str, *, kind: str = "file",
                   uri: str = "", sha256: str | None = None,
                   size: int | None = None, meta: dict | None = None,
                   version: int | None = None, run_id: str | None = None,
                   role: str = "output",
                   created_by: str | None = None) -> dict:
    """Insert one version and, when `run_id` is given, link it to that run."""
    name = name.strip()
    if not name:
        raise ValueError("artifact name is empty")
    kind = kind if kind in KINDS else "file"
    role = role if role in ROLES else "output"
    if version is None:
        version = await next_version(conn, project_id, name)
    artifact_id = uuid.uuid4().hex
    now = time.time()
    await conn.execute(sqlite_insert(Artifact).values(
        id=artifact_id, project_id=project_id, name=name, version=int(version),
        kind=kind, uri=uri, sha256=sha256, size=size,
        meta=json.dumps(meta or {}), run_id=run_id, created_by=created_by,
        created_at=now))
    if run_id:
        await conn.execute(sqlite_insert(ArtifactLink).values(
            artifact_id=artifact_id, run_id=run_id, role=role, created_at=now
        ).on_conflict_do_nothing())
    return await get(conn, artifact_id) or {}


async def get(conn, artifact_id: str) -> dict | None:
    item = _decode(as_row(await conn.execute(
        select_rows(Artifact).where(Artifact.id == artifact_id))))
    if item is not None:
        item["aliases"] = await aliases_for(conn, artifact_id)
        item["stage"] = await stage_for(conn, artifact_id)
    return item


async def stage_for(conn, artifact_id: str) -> str:
    """The lifecycle stage set on this version, or an empty string."""
    value = (await conn.execute(
        select(ArtifactStage.stage).where(
            ArtifactStage.artifact_id == artifact_id))).scalar_one_or_none()
    return str(value or "")


async def set_stage(conn, project_id: str, artifact_id: str, stage: str, *,
                    note: str = "", updated_by: str | None = None) -> str:
    """Move one artifact version to `stage`, replacing an earlier stage."""
    stage = (stage or "").strip().lower()
    if stage not in STAGES:
        raise ValueError(f"stage must be one of {', '.join(STAGES)}")
    await conn.execute(sqlite_insert(ArtifactStage).values(
        artifact_id=artifact_id, project_id=project_id, stage=stage,
        note=note[:2000], updated_by=updated_by, updated_at=time.time()
    ).on_conflict_do_update(
        index_elements=["artifact_id"],
        set_={"stage": stage, "note": note[:2000],
              "updated_by": updated_by, "updated_at": time.time()}))
    return stage


async def aliases_for(conn, artifact_id: str) -> list[str]:
    result = await conn.execute(
        select(ArtifactAlias.alias).where(
            ArtifactAlias.artifact_id == artifact_id)
        .order_by(ArtifactAlias.alias))
    return [entry["alias"] for entry in as_rows(result)]


async def set_alias(conn, project_id: str, artifact_id: str,
                    alias: str) -> dict:
    """Point `alias` at this version, replacing whatever it named before."""
    alias = alias.strip()
    if not ALIAS.match(alias):
        raise ValueError(
            "alias must be 1 to 64 characters of letters, digits, dot, "
            "dash or underscore, starting with a letter or digit")
    item = await get(conn, artifact_id)
    if item is None or item["project_id"] != project_id:
        raise ValueError("artifact not found")
    now = time.time()
    await conn.execute(
        sqlite_insert(ArtifactAlias).values(
            project_id=project_id, name=item["name"], alias=alias,
            artifact_id=artifact_id, updated_at=now)
        .on_conflict_do_update(
            index_elements=[ArtifactAlias.project_id, ArtifactAlias.name,
                            ArtifactAlias.alias],
            set_={"artifact_id": artifact_id, "updated_at": now}))
    return await resolve_alias(conn, project_id, item["name"], alias) or {}


async def remove_alias(conn, project_id: str, artifact_id: str,
                       alias: str) -> None:
    await conn.execute(sql_delete(ArtifactAlias).where(
        ArtifactAlias.project_id == project_id,
        ArtifactAlias.artifact_id == artifact_id,
        ArtifactAlias.alias == alias.strip()))


async def resolve_alias(conn, project_id: str, name: str,
                        alias: str) -> dict | None:
    row = as_row(await conn.execute(
        select(ArtifactAlias.artifact_id).where(
            ArtifactAlias.project_id == project_id,
            ArtifactAlias.name == name,
            ArtifactAlias.alias == alias.strip())))
    if row is None:
        return None
    return await get(conn, row["artifact_id"])


async def find(conn, project_id: str, name: str,
               version: int | None = None) -> dict | None:
    stmt = select_rows(Artifact).where(
        Artifact.project_id == project_id, Artifact.name == name)
    if version is None:
        stmt = stmt.order_by(Artifact.version.desc()).limit(1)
    else:
        stmt = stmt.where(Artifact.version == int(version))
    return _decode(as_row(await conn.execute(stmt)))


async def list_artifacts(conn, project_id: str, name: str = "", kind: str = "",
                         limit: int = 300) -> list[dict]:
    stmt = select_rows(Artifact).where(Artifact.project_id == project_id)
    if name:
        stmt = stmt.where(Artifact.name.like(f"%{name}%"))
    if kind:
        stmt = stmt.where(Artifact.kind == kind)
    result = await conn.execute(
        stmt.order_by(Artifact.name, Artifact.version.desc())
        .limit(max(1, min(limit, 1000))))
    stages = {row["artifact_id"]: row["stage"] for row in as_rows(
        await conn.execute(
            select(ArtifactStage.artifact_id, ArtifactStage.stage).where(
                ArtifactStage.project_id == project_id)))}
    out = []
    for item in as_rows(result):
        item = _decode(item) or {}
        item["aliases"] = await aliases_for(conn, item["id"])
        item["links"] = await links(conn, item["id"])
        item["stage"] = stages.get(item["id"], "")
        out.append(item)
    return out


async def links(conn, artifact_id: str) -> list[dict]:
    result = await conn.execute(
        select(ArtifactLink.run_id, ArtifactLink.role,
               ArtifactLink.created_at, Run.key.label("run_key"),
               Run.state.label("run_state"),
               Run.project_id.label("run_project_id"))
        .select_from(ArtifactLink.__table__.outerjoin(
            Run.__table__, Run.id == ArtifactLink.run_id))
        .where(ArtifactLink.artifact_id == artifact_id)
        .order_by(ArtifactLink.created_at))
    return as_rows(result)


async def link(conn, artifact_id: str, run_id: str, role: str = "output") -> None:
    role = role if role in ROLES else "output"
    await conn.execute(sqlite_insert(ArtifactLink).values(
        artifact_id=artifact_id, run_id=run_id, role=role,
        created_at=time.time()).on_conflict_do_nothing())


async def unlink(conn, artifact_id: str, run_id: str,
                 role: str = "output") -> None:
    await conn.execute(sql_delete(ArtifactLink).where(
        ArtifactLink.artifact_id == artifact_id, ArtifactLink.run_id == run_id,
        ArtifactLink.role == role))


async def for_run(conn, run_id: str) -> dict:
    """Artifacts this run consumed and produced, newest version per name."""
    result = await conn.execute(
        select(*Artifact.__table__.c, ArtifactLink.role)
        .select_from(ArtifactLink.__table__.join(
            Artifact.__table__, Artifact.id == ArtifactLink.artifact_id))
        .where(ArtifactLink.run_id == run_id)
        .order_by(Artifact.name, Artifact.version.desc()))
    inputs, outputs = [], []
    seen = set()
    for item in as_rows(result):
        item = _decode(item) or {}
        marker = (item["name"], item["role"])
        if marker in seen:
            continue
        seen.add(marker)
        (inputs if item["role"] == "input" else outputs).append(item)
    return {"inputs": inputs, "outputs": outputs}


async def lineage(conn, artifact_id: str, depth: int = 3,
                  budget: int = 60) -> dict:
    """Walk runs and artifacts around one artifact.

    Direction follows the data: a run points at what it produced and at an
    artifact it consumed points at that run. Depth counts hops through runs,
    so depth 1 is the artifact, its producing run and that run's other
    artifacts.
    """
    root = await get(conn, artifact_id)
    if root is None:
        return {"nodes": [], "edges": []}
    nodes: dict[str, dict] = {}
    edges: list[dict] = []

    def add_artifact(item: dict) -> bool:
        if item["id"] in nodes or len(nodes) >= budget:
            return False
        nodes[item["id"]] = {
            "id": item["id"], "type": "artifact", "label": item["name"],
            "version": item["version"], "kind": item["kind"],
            "project_id": item["project_id"],
        }
        return True

    def add_run(item: dict) -> None:
        if item["id"] in nodes or len(nodes) >= budget:
            return
        nodes[item["id"]] = {
            "id": item["id"], "type": "run", "label": item["key"],
            "state": item["state"], "project_id": item["project_id"],
        }

    add_artifact(root)
    frontier = [root]
    for _ in range(max(1, depth)):
        nxt: list[dict] = []
        for item in frontier:
            producers = as_rows(await conn.execute(
                select(*Run.__table__.c,
                       ArtifactLink.role.label("link_role")).distinct()
                .select_from(ArtifactLink.__table__.join(
                    Run.__table__, Run.id == ArtifactLink.run_id))
                .where(ArtifactLink.artifact_id == item["id"])
                .order_by(Run.updated_at.desc()).limit(12)))
            for produced_by in producers:
                if len(nodes) >= budget:
                    break
                add_run(produced_by)
                if produced_by["link_role"] == "input":
                    edges.append({"from": item["id"],
                                  "to": produced_by["id"], "role": "input"})
                else:
                    edges.append({"from": produced_by["id"],
                                  "to": item["id"], "role": "output"})
                others = as_rows(await conn.execute(
                    select(*Artifact.__table__.c, ArtifactLink.role)
                    .select_from(ArtifactLink.__table__.join(
                        Artifact.__table__,
                        Artifact.id == ArtifactLink.artifact_id))
                    .where(ArtifactLink.run_id == produced_by["id"])
                    .order_by(Artifact.name, Artifact.version.desc())
                    .limit(20)))
                for other in others:
                    child = _decode(other) or {}
                    if child["id"] == item["id"]:
                        continue
                    if add_artifact(child):
                        nxt.append(child)
                    if other["role"] == "input":
                        edges.append({"from": child["id"],
                                      "to": produced_by["id"], "role": "input"})
                    else:
                        edges.append({"from": produced_by["id"],
                                      "to": child["id"], "role": "output"})
        frontier = nxt
        if not frontier or len(nodes) >= budget:
            break

    unique = {(edge["from"], edge["to"], edge["role"]): edge for edge in edges}
    return {"nodes": list(nodes.values()), "edges": list(unique.values())}


async def delete(conn, artifact_id: str) -> None:
    await conn.execute(sql_delete(ArtifactLink).where(
        ArtifactLink.artifact_id == artifact_id))
    await conn.execute(sql_delete(ArtifactAlias).where(
        ArtifactAlias.artifact_id == artifact_id))
    await conn.execute(sql_delete(Artifact).where(Artifact.id == artifact_id))