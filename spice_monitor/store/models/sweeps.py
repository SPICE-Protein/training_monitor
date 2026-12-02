# SPDX-License-Identifier: AGPL-3.0-or-later

"""Sweep definitions and their trials."""
from __future__ import annotations

from sqlalchemy import Float, Index, Integer, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, _pk_text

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
