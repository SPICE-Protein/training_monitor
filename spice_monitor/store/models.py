# SPDX-License-Identifier: AGPL-3.0-or-later

"""SQLAlchemy models for the existing SQLite schema.

Column types stay close to what SQLite already stores: times and scores are
`Float`, ids, JSON documents and free text are `Text`, flags are `Integer`.
JSON is still encoded by the store layer, so every row that reaches the API
has the same shape it had when it was read from a `sqlite3.Row`.

`create_all` only builds tables that are missing. An existing database file
is opened as-is, which is why the server-side defaults below match the
original DDL: a write that omits a column must land the same value.
"""
from __future__ import annotations

from sqlalchemy import (Float, Index, Integer, Text, UniqueConstraint)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def _pk_text() -> Mapped[str]:
    return mapped_column(Text, primary_key=True)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = _pk_text()
    email: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_admin: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    disabled: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    last_login_at: Mapped[float | None] = mapped_column(Float)


class OidcState(Base):
    __tablename__ = "oidc_states"

    state: Mapped[str] = _pk_text()
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (Index("auth_sessions_user", "user_id"),)

    id: Mapped[str] = _pk_text()
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    expires_at: Mapped[float] = mapped_column(Float, nullable=False)
    user_agent: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    ip: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


class ApiToken(Base):
    __tablename__ = "api_tokens"
    __table_args__ = (Index("api_tokens_user", "user_id"),)

    id: Mapped[str] = _pk_text()
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    prefix: Mapped[str] = mapped_column(Text, nullable=False)
    scopes: Mapped[str] = mapped_column(Text, nullable=False, server_default="read")
    project_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    last_used_at: Mapped[float | None] = mapped_column(Float)
    expires_at: Mapped[float | None] = mapped_column(Float)
    revoked_at: Mapped[float | None] = mapped_column(Float)


class Invite(Base):
    __tablename__ = "invites"
    __table_args__ = (Index("invites_created", "created_at"),)

    id: Mapped[str] = _pk_text()
    code_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    prefix: Mapped[str] = mapped_column(Text, nullable=False)
    email: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    expires_at: Mapped[float | None] = mapped_column(Float)
    used_by: Mapped[str | None] = mapped_column(Text)
    used_at: Mapped[float | None] = mapped_column(Float)
    revoked_at: Mapped[float | None] = mapped_column(Float)


class Org(Base):
    __tablename__ = "orgs"

    id: Mapped[str] = _pk_text()
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class OrgMember(Base):
    __tablename__ = "org_members"

    org_id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(Text, primary_key=True)
    role: Mapped[str] = mapped_column(Text, nullable=False, server_default="member")


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("org_id", "slug"),)

    id: Mapped[str] = _pk_text()
    org_id: Mapped[str] = mapped_column(Text, nullable=False)
    slug: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default="generic")
    config: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    flow_id: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    archived: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")


class ProjectMember(Base):
    __tablename__ = "project_members"

    project_id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(Text, primary_key=True)
    role: Mapped[str] = mapped_column(Text, nullable=False, server_default="viewer")


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (
        UniqueConstraint("project_id", "key"),
        Index("runs_project", "project_id", "updated_at"),
    )

    id: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default="running")
    config: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    summary: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    tags: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")
    color: Mapped[str | None] = mapped_column(Text)
    adapter: Mapped[str | None] = mapped_column(Text)
    external_id: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)
    heartbeat_at: Mapped[float | None] = mapped_column(Float)


class RunGrant(Base):
    """One account's read access to one run, outside its project membership."""

    __tablename__ = "run_grants"
    __table_args__ = (UniqueConstraint("run_id", "user_id"),)

    id: Mapped[str] = _pk_text()
    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class RunSession(Base):
    """The `sessions` table. Named differently because SQLAlchemy owns `Session`."""

    __tablename__ = "sessions"
    __table_args__ = (Index("sessions_run", "run_id", "started_at"),)

    id: Mapped[str] = _pk_text()
    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    adapter: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    external_id: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default="running")
    started_at: Mapped[float | None] = mapped_column(Float)
    ended_at: Mapped[float | None] = mapped_column(Float)
    gpu_hours: Mapped[float | None] = mapped_column(Float)
    harvest_state: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    notes: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


class Metric(Base):
    __tablename__ = "metrics"
    __table_args__ = (
        Index("metrics_step", "run_id", "key", "step"),
        {"sqlite_with_rowid": False},
    )

    run_id: Mapped[str] = mapped_column(Text, primary_key=True)
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    step: Mapped[float] = mapped_column(Float, primary_key=True)
    attempt: Mapped[int] = mapped_column(Integer, primary_key=True, server_default="0")
    wall: Mapped[float | None] = mapped_column(Float)
    value: Mapped[float | None] = mapped_column(Float)


class RunTable(Base):
    """The `tables` table: a small grid a run logged, keyed by kind."""

    __tablename__ = "tables"

    run_id: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    header: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")
    rows: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")
    nrows: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    sha256: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class Media(Base):
    __tablename__ = "media"
    __table_args__ = (Index("media_run", "run_id", "key", "step"),)

    id: Mapped[str] = _pk_text()
    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    step: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    mime: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="application/octet-stream")
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class Source(Base):
    """The `sources` table: read offset per watched file."""

    __tablename__ = "sources"

    path: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    offset: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    size: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    mtime: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    sha256: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")


class EventFile(Base):
    __tablename__ = "event_files"
    __table_args__ = (Index("event_files_run", "run_id"),)

    path: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    offset: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    size: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    mtime: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    inode: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")


class Layout(Base):
    __tablename__ = "layouts"

    project_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    doc: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class Annotation(Base):
    __tablename__ = "annotations"
    __table_args__ = (
        Index("annotations_run", "run_id", "step"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    step: Mapped[float | None] = mapped_column(Float)
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default="note")
    text: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class Flow(Base):
    __tablename__ = "flows"
    __table_args__ = (Index("flows_project", "project_id", "updated_at"),)

    id: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    doc: Mapped[str] = mapped_column(
        Text, nullable=False, server_default='{"nodes":[],"edges":[]}')
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class FlowRun(Base):
    __tablename__ = "flow_runs"
    __table_args__ = (Index("flow_runs_flow", "flow_id", "started_at"),)

    id: Mapped[str] = _pk_text()
    flow_id: Mapped[str] = mapped_column(Text, nullable=False)
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    trigger: Mapped[str] = mapped_column(Text, nullable=False)
    ctx: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    result: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="running")
    started_at: Mapped[float] = mapped_column(Float, nullable=False)
    ended_at: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


class RunGraph(Base):
    __tablename__ = "run_graphs"
    __table_args__ = (Index("run_graphs_project", "project_id", "updated_at"),)

    id: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    doc: Mapped[str] = mapped_column(
        Text, nullable=False, server_default='{"nodes":[],"edges":[]}')
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class GraphRun(Base):
    __tablename__ = "graph_runs"
    __table_args__ = (Index("graph_runs_graph", "graph_id", "started_at"),)

    id: Mapped[str] = _pk_text()
    graph_id: Mapped[str] = mapped_column(Text, nullable=False)
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    trigger: Mapped[str] = mapped_column(Text, nullable=False, server_default="manual")
    ctx: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    doc: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="running")
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    started_at: Mapped[float] = mapped_column(Float, nullable=False)
    ended_at: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


class GraphNodeRun(Base):
    __tablename__ = "graph_node_runs"

    graph_run_id: Mapped[str] = mapped_column(Text, primary_key=True)
    node_id: Mapped[str] = mapped_column(Text, primary_key=True)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    run_id: Mapped[str | None] = mapped_column(Text)
    session_id: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[str | None] = mapped_column(Text)
    output: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    started_at: Mapped[float | None] = mapped_column(Float)
    ended_at: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


class ExecJob(Base):
    __tablename__ = "exec_jobs"
    __table_args__ = (Index("exec_jobs_project", "project_id", "created_at"),)

    id: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    spec: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    flow_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)
    error: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        Index("notifications_project", "project_id", "created_at"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    run_id: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    target: Mapped[str] = mapped_column(Text, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="sent")
    error: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (Index("tasks_project", "project_id", "status", "position"),)

    id: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="backlog")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="2")
    assignee_id: Mapped[str | None] = mapped_column(Text)
    run_id: Mapped[str | None] = mapped_column(Text)
    position: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = _pk_text()
    value: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class Audit(Base):
    __tablename__ = "audit"
    __table_args__ = ({"sqlite_autoincrement": True},)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str | None] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    target: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    detail: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class Artifact(Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        UniqueConstraint("project_id", "name", "version"),
        Index("artifacts_name", "project_id", "name", "version"),
        Index("artifacts_sha", "project_id", "sha256"),
    )

    id: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default="file")
    uri: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    sha256: Mapped[str | None] = mapped_column(Text)
    size: Mapped[int | None] = mapped_column(Integer)
    meta: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    run_id: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class ArtifactLink(Base):
    __tablename__ = "artifact_links"
    __table_args__ = (Index("artifact_links_run", "run_id"),)

    artifact_id: Mapped[str] = mapped_column(Text, primary_key=True)
    run_id: Mapped[str] = mapped_column(Text, primary_key=True)
    role: Mapped[str] = mapped_column(Text, primary_key=True, server_default="output")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class ArtifactAlias(Base):
    """A moving label on one version, scoped to the artifact name.

    `best` and `prod` point at a version and follow it as new versions are
    registered. The alias is per (project, artifact name), so two different
    collections can both carry `best`.
    """
    __tablename__ = "artifact_aliases"
    __table_args__ = (Index("artifact_aliases_target", "artifact_id"),)

    project_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    alias: Mapped[str] = mapped_column(Text, primary_key=True)
    artifact_id: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class Dataset(Base):
    __tablename__ = "datasets"
    __table_args__ = (UniqueConstraint("project_id", "name"),)

    id: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class DatasetVersion(Base):
    __tablename__ = "dataset_versions"
    __table_args__ = (
        UniqueConstraint("dataset_id", "version"),
        UniqueConstraint("dataset_id", "digest"),
    )

    id: Mapped[str] = _pk_text()
    dataset_id: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    digest: Mapped[str] = mapped_column(Text, nullable=False)
    manifest: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")
    n_files: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    size: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (Index("reports_project", "project_id", "updated_at"),)

    id: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    doc: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)
    share_hash: Mapped[str | None] = mapped_column(Text, unique=True)
    share_prefix: Mapped[str | None] = mapped_column(Text)
    share_created_at: Mapped[float | None] = mapped_column(Float)
    share_expires_at: Mapped[float | None] = mapped_column(Float)


class Sweep(Base):
    __tablename__ = "sweeps"
    __table_args__ = (
        UniqueConstraint("project_id", "name"),
        Index("sweeps_project", "project_id", "created_at"),
    )

    id: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    method: Mapped[str] = mapped_column(Text, nullable=False, server_default="grid")
    spec: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default="open")
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class SweepTrial(Base):
    __tablename__ = "sweep_trials"
    __table_args__ = (
        UniqueConstraint("sweep_id", "index_no"),
        Index("sweep_trials_state", "sweep_id", "state", "index_no"),
        Index("sweep_trials_run", "run_id"),
    )

    id: Mapped[str] = _pk_text()
    sweep_id: Mapped[str] = mapped_column(Text, nullable=False)
    index_no: Mapped[int] = mapped_column(Integer, nullable=False)
    params: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    claimed_by: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    rung: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    resource: Mapped[int | None] = mapped_column(Integer)
    run_id: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class LlmSpan(Base):
    __tablename__ = "llm_spans"
    __table_args__ = (
        UniqueConstraint("project_id", "trace_id", "span_id"),
        Index("llm_spans_trace", "project_id", "trace_id", "started_at"),
    )

    id: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    trace_id: Mapped[str] = mapped_column(Text, nullable=False)
    span_id: Mapped[str] = mapped_column(Text, nullable=False)
    parent_id: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    name: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default="llm")
    model: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="ok")
    started_at: Mapped[float] = mapped_column(Float, nullable=False)
    ended_at: Mapped[float | None] = mapped_column(Float)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    cost: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    attributes: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    run_id: Mapped[str | None] = mapped_column(Text)


class LlmScore(Base):
    __tablename__ = "llm_scores"
    __table_args__ = (Index("llm_scores_trace", "project_id", "trace_id"),)

    id: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    trace_id: Mapped[str] = mapped_column(Text, nullable=False)
    span_id: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    score: Mapped[float] = mapped_column(Float, nullable=False)
    comment: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)

class LlmEvalSet(Base):
    __tablename__ = "llm_eval_sets"
    __table_args__ = (UniqueConstraint("project_id", "name"),)

    id: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False,
                                             server_default="")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class LlmEvalItem(Base):
    __tablename__ = "llm_eval_items"
    __table_args__ = (UniqueConstraint("set_id", "index_no"),)

    id: Mapped[str] = _pk_text()
    set_id: Mapped[str] = mapped_column(Text, nullable=False)
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    index_no: Mapped[int] = mapped_column(Integer, nullable=False)
    input: Mapped[str] = mapped_column(Text, nullable=False)
    expected: Mapped[str] = mapped_column(Text, nullable=False,
                                          server_default="")
    meta: Mapped[str] = mapped_column(Text, nullable=False,
                                      server_default="{}")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class LlmEvalRun(Base):
    __tablename__ = "llm_eval_runs"
    __table_args__ = (Index("llm_eval_runs_set", "set_id", "created_at"),)

    id: Mapped[str] = _pk_text()
    set_id: Mapped[str] = mapped_column(Text, nullable=False)
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False,
                                       server_default="running")
    n_items: Mapped[int] = mapped_column(Integer, nullable=False,
                                         server_default="0")
    n_scored: Mapped[int] = mapped_column(Integer, nullable=False,
                                          server_default="0")
    mean_score: Mapped[float | None] = mapped_column(Float)
    pass_rate: Mapped[float | None] = mapped_column(Float)
    threshold: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str] = mapped_column(Text, nullable=False,
                                       server_default="")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    ended_at: Mapped[float | None] = mapped_column(Float)


class LlmEvalResult(Base):
    __tablename__ = "llm_eval_results"
    __table_args__ = (UniqueConstraint("run_id", "item_id"),)

    id: Mapped[str] = _pk_text()
    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    item_id: Mapped[str] = mapped_column(Text, nullable=False)
    index_no: Mapped[int] = mapped_column(Integer, nullable=False)
    output: Mapped[str] = mapped_column(Text, nullable=False,
                                        server_default="")
    score: Mapped[float | None] = mapped_column(Float)
    passed: Mapped[int | None] = mapped_column(Integer)
    comment: Mapped[str] = mapped_column(Text, nullable=False,
                                         server_default="")
