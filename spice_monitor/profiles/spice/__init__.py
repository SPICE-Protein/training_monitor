# SPDX-License-Identifier: AGPL-3.0-or-later

"""The SPICE post-train preset.

Everything SPICE-specific lives here: the source that reads the post-train
build directory, the session driver that merges lineage state, the dashboard
layout and the flows a new SPICE project starts with. The core monitor does
not import any of it directly.
"""
from __future__ import annotations

from ...exec.drivers import register as register_driver
from ...sources.registry import SourceType, register as register_source
from ..base import Profile
from .driver import SpiceDriver
from .layout import LAYOUT
from ...server import table_views
from .source import SpiceSource
from .tables import dedup_pathb


def _source(src: dict, project_id: str):
    build_dir = src.get("build_dir")
    if not build_dir:
        return None
    return SpiceSource(str(build_dir), project_id)


register_source(SourceType(
    kind="spice-state",
    label="SPICE post-train state",
    description=("Watches build_dir/state/runs/posttrain for metrics, coverage "
                 "and candidate CSVs. Training code does not change."),
    fields=(
        {"name": "build_dir", "label": "Build directory", "required": True,
         "placeholder": "/root/spice_posttrain/build/kaggle_posttrain"},
    ),
    factory=_source))
register_driver("spice", SpiceDriver)
table_views.register("pathb", dedup_pathb)

PROFILE = Profile(
    key="spice-posttrain",
    label="SPICE post-train",
    description="Protein lineage: episode metrics, Path-B candidates and a versioned state.",
    driver="spice",
    source_types=("spice-state",),
    default_flows=("failed", "session"),
    layout="spice-posttrain",
    panel_layout=LAYOUT,
    run_cards=(
        {"label": "Episodes", "key": "episodes", "max": "max_episodes"},
        {"label": "Best Q", "key": "best_q"},
        {"label": "Last Q", "key": "last_q"},
        {"label": "Survivors", "key": "last_survivors"},
        {"label": "Path-B", "key": "pathb_n"},
    ),
    metric_keys=("b_q_mean", "site_q_mean", "fit_best"),
    table_labels={"pathb": "Path-B", "coverage": "Coverage"},
    progress="episode",
    progress_plural="episodes",
    target_label="protein",
    placeholders={
        "project_name": "Posttrain lineage v3",
        "project_slug": "posttrain-v3",
        "run_key": "1hyq",
        "import_run": "1hyq",
    },
    notes=(
        "A new project gets a session.done flow that continues the same "
        "protein until its episode budget, then moves to the next one.",
    ),
)
