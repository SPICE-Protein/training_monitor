# SPDX-License-Identifier: AGPL-3.0-or-later

"""Regenerate the VisualDL fixture under tests/fixtures/visualdl.

VisualDL itself writes the file, so a parser bug that only shows up against
the real writer fails a test. It is not produced by this repository's proto
builder.

    uv run --no-project --with visualdl python tools/make_visualdl_fixture.py

The fixture is checked in. Regenerating changes the file name (it carries a
timestamp), which is why the tests only assert contents.
"""
from __future__ import annotations

import os
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "fixtures", "visualdl")


def main() -> None:
    from visualdl import LogWriter

    run_dir = os.path.join(OUT, "run-a")
    if os.path.isdir(run_dir):
        shutil.rmtree(run_dir)
    os.makedirs(run_dir, exist_ok=True)
    with LogWriter(logdir=run_dir, display_name="Real VDL") as writer:
        for step in range(1, 4):
            writer.add_scalar("train/loss", 1.0 / step, step)
            writer.add_scalar("eval/acc", 0.5 + step / 10.0, step - 1)
        writer.add_scalars("sin_and_cos", {"sin": 0.1, "cos": 0.9}, 3)
        writer.add_hparams({"lr": 0.01, "batch": 32, "opt": "sgd"},
                           ["train/loss"])


if __name__ == "__main__":
    main()
