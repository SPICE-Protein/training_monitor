# SPDX-License-Identifier: AGPL-3.0-or-later

"""Model serving endpoints and production drift checks."""
from __future__ import annotations

from sqlalchemy import Float, Index, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, _pk_text


class Deployment(Base):
    __tablename__ = "deployments"
    __table_args__ = (
        Index("deployments_project", "project_id", "updated_at"),
    )

    id: Mapped[str] = _pk_text()
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    backend: Mapped[str] = mapped_column(Text, nullable=False, server_default="docker_http")
    endpoint_url: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="active")
    traffic_weight: Mapped[int] = mapped_column(Integer, nullable=False, server_default="100")
    config: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class DriftCheck(Base):
    __tablename__ = "drift_checks"
    __table_args__ = (
        Index("drift_checks_dep", "deployment_id", "checked_at"),
    )

    id: Mapped[str] = _pk_text()
    deployment_id: Mapped[str] = mapped_column(Text, nullable=False)
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    metric: Mapped[str] = mapped_column(Text, nullable=False, server_default="psi")
    score: Mapped[float] = mapped_column(Float, nullable=False)
    threshold: Mapped[float] = mapped_column(Float, nullable=False, server_default="0.2")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="ok")
    detail: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    checked_at: Mapped[float] = mapped_column(Float, nullable=False)
