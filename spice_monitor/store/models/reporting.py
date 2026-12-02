# SPDX-License-Identifier: AGPL-3.0-or-later

"""Reports and the tokens that publish them."""
from __future__ import annotations

from sqlalchemy import Float, Index, Integer, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, _pk_text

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
