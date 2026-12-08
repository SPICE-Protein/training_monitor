# SPDX-License-Identifier: AGPL-3.0-or-later

"""Artifact versions, their links and dataset versions."""
from __future__ import annotations

from sqlalchemy import Float, Index, Integer, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, _pk_text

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


class ArtifactStage(Base):
    """The lifecycle stage of one artifact version.

    The stage sits in its own table so `create_all` adds it to an existing
    database without altering `artifacts`, and so moving a version through
    staging does not rewrite the version row.
    """
    __tablename__ = "artifact_stages"
    __table_args__ = (
        Index("artifact_stages_project", "project_id", "stage"),
    )

    artifact_id: Mapped[str] = mapped_column(Text, primary_key=True)
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    stage: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    updated_by: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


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
    external_uri: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    stats: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
