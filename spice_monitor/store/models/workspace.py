# SPDX-License-Identifier: AGPL-3.0-or-later

"""Project workspaces that are backed by a Git repository."""
from __future__ import annotations

from sqlalchemy import Float, Text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class GitSync(Base):
    """The repository one project clones into its workspace.

    A project has at most one repository. The row is also the sync journal:
    `cloning` and `pulling` are live states, `ready` carries the commit that
    is checked out, and `failed` keeps the error so the Files page can show
    what to fix without reading the server log.
    """
    __tablename__ = "git_syncs"

    project_id: Mapped[str] = mapped_column(Text, primary_key=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    branch: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    directory: Mapped[str] = mapped_column(Text, nullable=False,
                                           server_default="")
    state: Mapped[str] = mapped_column(Text, nullable=False,
                                       server_default="cloning")
    commit: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    error: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    updated_by: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[float] = mapped_column(Float, nullable=False)
    ended_at: Mapped[float | None] = mapped_column(Float)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)
