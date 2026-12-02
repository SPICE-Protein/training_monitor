# SPDX-License-Identifier: AGPL-3.0-or-later

"""Every query goes through the ORM.

A hand-written SQL string that drifts from the models is the kind of mistake
that only shows up in production, and the migration to SQLAlchemy is easy to
undo one `conn.execute("...")` at a time. This walks the package and refuses
statement keywords outside the one place that needs them: the column patch in
`store/db.py`, which no ORM API can express.
"""
from __future__ import annotations

import re
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "spice_monitor"

# A SQL statement inside a Python string, not prose in a docstring that
# happens to mention a table. The keywords are matched case-insensitively
# and must be followed by something that looks like the statement.
STATEMENT = re.compile(
    r"\b(SELECT\s+[\w*\"'`]|INSERT\s+INTO\s+\w|UPDATE\s+\w+\s+SET\s|"
    r"DELETE\s+FROM\s+\w)", re.IGNORECASE)

# db.py patches a column that `create_all` cannot add to an existing table.
ALLOWED = {"store/db.py"}


def _offenders() -> list[str]:
    found = []
    for path in sorted(PACKAGE.rglob("*.py")):
        relative = path.relative_to(PACKAGE).as_posix()
        if relative in ALLOWED:
            continue
        for number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1):
            if STATEMENT.search(line):
                found.append(f"{relative}:{number}: {line.strip()}")
    return found


def test_the_package_holds_no_sql_statements():
    offenders = _offenders()
    assert offenders == [], (
        "route these through the store layer or an ORM expression:\n"
        + "\n".join(offenders))