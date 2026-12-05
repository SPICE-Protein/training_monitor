# SPDX-License-Identifier: AGPL-3.0-or-later

"""Project profiles: the pipeline conventions a project opts into.

`generic` is the default and `spice-posttrain` is the built-in preset. The
folder ships no other pipeline: a fork keeps its own preset outside this
tree, so the core never grows one project's conventions. The registry is the
only place the core asks "what kind of project is this".
"""
from __future__ import annotations

from .base import Profile
from .spice import PROFILE as SPICE

GENERIC = Profile(
    key="generic",
    label="Generic",
    description="Track any trainer that writes metrics, without a pipeline preset.",
    driver="generic",
    source_types=("csv-dir", "event-dir", "visualdl-dir"),
    default_flows=("failed", "session"),
    layout="generic",
    run_cards=(),
    progress="step",
    progress_plural="steps",
    target_label="run",
    placeholders={
        "project_name": "Experiments",
        "project_slug": "experiments",
        "run_key": "run-1",
        "import_run": "run-1",
    },
)

PROFILES: dict[str, Profile] = {profile.key: profile
                                for profile in (GENERIC, SPICE)}


def get(kind: str | None) -> Profile:
    """The profile for a project kind; unknown kinds fall back to generic."""
    return PROFILES.get(kind or "", GENERIC)


def names() -> list[str]:
    return list(PROFILES)


def schema() -> list[dict]:
    return [profile.view() for profile in PROFILES.values()]
