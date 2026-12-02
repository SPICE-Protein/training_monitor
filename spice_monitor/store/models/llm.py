# SPDX-License-Identifier: AGPL-3.0-or-later

"""LLM spans, traces and evaluation tables."""
from __future__ import annotations

from sqlalchemy import Float, Index, Integer, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, _pk_text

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
