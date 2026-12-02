# SPDX-License-Identifier: AGPL-3.0-or-later

"""Flows, run graphs and the executor jobs they produce."""
from __future__ import annotations

from sqlalchemy import Float, Index, Integer, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, _pk_text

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
