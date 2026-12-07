# SPDX-License-Identifier: AGPL-3.0-or-later

"""Notifications, board tasks, settings and the audit trail."""
from __future__ import annotations

from sqlalchemy import Float, Index, Integer, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, _pk_text

class RunHealth(Base):
    """One open or resolved health finding for a run.

    A unique (run_id, kind) pair is the dedup key: a stalled run alerts once
    and the row is resolved when the heartbeat returns, not once per tick.
    """
    __tablename__ = "run_health"
    __table_args__ = (
        UniqueConstraint("run_id", "kind"),
        Index("run_health_project", "project_id", "state"),
    )

    id: Mapped[str] = _pk_text()
    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    project_id: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default="open")
    detail: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    first_seen: Mapped[float] = mapped_column(Float, nullable=False)
    last_seen: Mapped[float] = mapped_column(Float, nullable=False)
    notified_at: Mapped[float | None] = mapped_column(Float)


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


class ComputeAccount(Base):
    """A provider login an executor can use, with its secrets on disk.

    The row carries everything the API may return: provider, label, the
    account name the provider reports and the last check. Credentials live
    in a per-account directory under the data directory, because a Kaggle
    OAuth bundle and a browser cookie jar are large, provider-shaped
    documents that no query needs to see. Deleting the row deletes the
    directory; a secret must never reach a response body.
    """
    __tablename__ = "compute_accounts"
    __table_args__ = (Index("compute_accounts_provider", "provider"),)

    id: Mapped[str] = _pk_text()
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    username: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    is_default: Mapped[int] = mapped_column(Integer, nullable=False,
                                            server_default="0")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)
    last_checked_at: Mapped[float | None] = mapped_column(Float)
    last_status: Mapped[str] = mapped_column(Text, nullable=False,
                                             server_default="unchecked")
    last_error: Mapped[str] = mapped_column(Text, nullable=False,
                                            server_default="")


class Audit(Base):
    __tablename__ = "audit"
    __table_args__ = ({"sqlite_autoincrement": True},)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str | None] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    target: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    detail: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
