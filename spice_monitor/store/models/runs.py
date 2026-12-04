# SPDX-License-Identifier: AGPL-3.0-or-later

"""Runs, their metrics, tables, media, sources and shared samples."""
from __future__ import annotations

from sqlalchemy import Float, Index, Integer, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, _pk_text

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
    # The column keeps its old name so an existing database opens unchanged.
    session_state: Mapped[str] = mapped_column("harvest_state", Text,
                                               nullable=False, server_default="")
    notes: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


class Metric(Base):
    __tablename__ = "metrics"
    __table_args__ = (
        Index("metrics_step", "run_id", "key", "step"),
        # A client assigns one id per point, so a batch retried after a lost
        # response is stored once. Rows written before ids existed keep the
        # empty default and are left out of the index.
        Index("metrics_point", "run_id", "point_id", unique=True,
              sqlite_where=text("point_id != ''")),
        {"sqlite_with_rowid": False},
    )

    run_id: Mapped[str] = mapped_column(Text, primary_key=True)
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    step: Mapped[float] = mapped_column(Float, primary_key=True)
    attempt: Mapped[int] = mapped_column(Integer, primary_key=True, server_default="0")
    wall: Mapped[float | None] = mapped_column(Float)
    value: Mapped[float | None] = mapped_column(Float)
    point_id: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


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
