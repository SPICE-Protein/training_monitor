# SPDX-License-Identifier: AGPL-3.0-or-later

"""What a pipeline profile declares.

The monitor's core knows about projects, runs, metrics, sessions and flows.
A profile adds the conventions of one training pipeline: which source reads
its files, which session driver collects its state, which flows a new project
starts with, and how the dashboard should label progress. Everything the UI
needs is on the descriptor, so no route needs a hardcoded pipeline name.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Profile:
    key: str
    label: str
    description: str
    driver: str = "generic"
    source_types: tuple[str, ...] = ()
    default_flows: tuple[str, ...] = ("failed",)
    layout: str = "generic"
    panel_layout: dict | None = field(default=None, repr=False)
    run_cards: tuple[dict, ...] = ()
    metric_keys: tuple[str, ...] = ()
    table_labels: dict = field(default_factory=dict)
    progress: str = "step"
    progress_plural: str = "steps"
    target_label: str = "run"
    placeholders: dict = field(default_factory=dict)
    notes: tuple[str, ...] = ()

    def view(self) -> dict:
        """The public shape served by /api/v1/profiles."""
        return {
            "key": self.key,
            "label": self.label,
            "description": self.description,
            "source_types": list(self.source_types),
            "default_flows": list(self.default_flows),
            "layout": self.layout,
            "run_cards": list(self.run_cards),
            "metric_keys": list(self.metric_keys),
            "table_labels": dict(self.table_labels),
            "progress": self.progress,
            "progress_plural": self.progress_plural,
            "target_label": self.target_label,
            "placeholders": dict(self.placeholders),
            "notes": list(self.notes),
        }
