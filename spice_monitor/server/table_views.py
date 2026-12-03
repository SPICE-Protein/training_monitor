# SPDX-License-Identifier: AGPL-3.0-or-later

"""Per-table normalisers a profile can contribute.

A table is stored as written by the trainer. Some tables publish a row more
than once as a run is retried, and the reader wants the latest row per key.
The profile that knows the key registers a normaliser instead of teaching
the run API about its table names.
"""
from __future__ import annotations

from typing import Callable

NORMALIZERS: dict[str, Callable[[list[str], list[list[str]]],
                                list[list[str]]]] = {}


def register(kind: str, fn: Callable) -> None:
    NORMALIZERS[kind] = fn


def apply(kind: str, header: list[str], rows: list[list[str]]) -> list[list[str]]:
    """Normalise a table by its kind, or by the prefix before a suffix."""
    fn = NORMALIZERS.get(kind)
    if fn is None:
        fn = next((value for name, value in NORMALIZERS.items()
                   if kind.startswith(name)), None)
    return fn(header, rows) if fn else rows
