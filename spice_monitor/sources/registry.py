# SPDX-License-Identifier: AGPL-3.0-or-later

"""Source types a project can watch.

The generic monitors (a CSV directory, a TensorBoard logdir and a VisualDL
logdir) are built in.
A pipeline profile registers the source that understands its own layout, so
`source_for` never has to know which trainer wrote the files. The schema is
served to the project wizard, the same way adapter schemas are.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .csv_dir import CsvDirSource
from .event_dir import EventDirSource
from .visualdl_dir import VisualDLDirSource


@dataclass
class SourceType:
    kind: str
    label: str
    description: str
    fields: tuple[dict, ...]
    factory: Callable[[dict, str], object | None] = field(repr=False)


def _csv_dir(src: dict, project_id: str):
    if not src.get("dir"):
        return None
    return CsvDirSource(str(src["dir"]), project_id,
                        str(src.get("metrics") or "metrics.csv"))


def _event_dir(src: dict, project_id: str):
    if not src.get("dir"):
        return None
    return EventDirSource(str(src["dir"]), project_id,
                          bool(src.get("merge_ranks", True)))


def _visualdl_dir(src: dict, project_id: str):
    if not src.get("dir"):
        return None
    return VisualDLDirSource(str(src["dir"]), project_id,
                             bool(src.get("merge_ranks", True)))


BUILTIN = [
    SourceType(
        kind="csv-dir",
        label="CSV directory",
        description="One folder per run, each with metrics.csv and optional tables.",
        fields=(
            {"name": "dir", "label": "Directory", "required": True,
             "placeholder": "/data/experiments"},
            {"name": "metrics", "label": "Metrics file", "default": "metrics.csv"},
        ),
        factory=_csv_dir),
    SourceType(
        kind="event-dir",
        label="TensorBoard logdir",
        description="Reads events.out.tfevents files in place.",
        fields=(
            {"name": "dir", "label": "Logdir", "required": True,
             "placeholder": "/data/tensorboard"},
            {"name": "merge_ranks", "label": "Fold rankN folders into the run",
             "type": "bool", "default": True},
        ),
        factory=_event_dir),
    SourceType(
        kind="visualdl-dir",
        label="VisualDL logdir",
        description="Reads vdlrecords.*.log files written by VisualDL or "
                    "PaddlePaddle's VisualDL callback.",
        fields=(
            {"name": "dir", "label": "Logdir", "required": True,
             "placeholder": "/data/visualdl"},
            {"name": "merge_ranks", "label": "Fold rankN folders into the run",
             "type": "bool", "default": True},
        ),
        factory=_visualdl_dir),
]

_CUSTOM: dict[str, SourceType] = {}


def register(source: SourceType) -> None:
    """Let a profile add the source type for its pipeline layout."""
    _CUSTOM[source.kind] = source


def all_types() -> list[SourceType]:
    return BUILTIN + list(_CUSTOM.values())


def get(kind: str | None) -> SourceType | None:
    return next((source for source in all_types() if source.kind == kind), None)


def schema() -> list[dict]:
    """Every known source type, ready for the wizard."""
    out = []
    for source in all_types():
        out.append({"type": source.kind, "label": source.label,
                    "description": source.description,
                    "fields": list(source.fields)})
    return out


def build(src: dict, project_id: str):
    """The watcher for one `config.source` block, or None for push-only."""
    src = src or {}
    kind = src.get("type")
    source = get(kind)
    return source.factory(src, project_id) if source else None
