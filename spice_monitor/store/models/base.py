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

