# SPDX-License-Identifier: AGPL-3.0-or-later

"""Panel catalog and the layouts a new project starts with.

The catalog is served to the browser, which renders a config form from each
field and a chart from the panel type. A layout is a list of placed panels in
a 12 column grid, stored per project, so any layout can be opened as a wall
display from one URL.

Nothing here belongs to one training pipeline. A line panel with no keys
plots the first metrics the run has, a stat panel reads whatever the run
summary holds, and a heatmap uses the first two columns of the table it is
pointed at. The SPICE preset is one stored layout among others.
"""
from __future__ import annotations

import json

PANELS = [
    {"type": "stat", "title": "Summary numbers",
     "description": "Latest values from the run summary, or the fields listed in config.stats.",
     "fields": []},
    {"type": "line", "title": "Line chart",
     "description": "Metric keys over steps. Several runs overlay; no keys means the run's first metrics.",
     "fields": [
         {"name": "keys", "label": "Metrics", "type": "keys", "default": []},
         {"name": "smooth", "label": "Smoothing (0 to 1)", "type": "number",
          "default": 0},
         {"name": "log", "label": "Log y axis", "type": "bool", "default": False},
         {"name": "expr", "label": "Expression (a - b, a / c)", "type": "text",
          "default": ""},
     ]},
    {"type": "overlay", "title": "Runs overlay",
     "description": "The runs you pick in the header, one line per run on one metric.",
     "fields": [
         {"name": "keys", "label": "Metric", "type": "keys", "default": []},
         {"name": "smooth", "label": "Smoothing (0 to 1)", "type": "number",
          "default": 0},
         {"name": "log", "label": "Log y axis", "type": "bool", "default": False},
     ]},
    {"type": "scatter", "title": "Scatter",
     "description": "One metric against another, one point per step.",
     "fields": [
         {"name": "x", "label": "x metric", "type": "key", "default": ""},
         {"name": "y", "label": "y metric", "type": "key", "default": ""},
     ]},
    {"type": "bar", "title": "Bar chart",
     "description": "Latest value per run for a metric.",
     "fields": [{"name": "key", "label": "Metric", "type": "key",
                 "default": ""}]},
    {"type": "histogram", "title": "Histogram",
     "description": "Distribution of one metric across steps.",
     "fields": [{"name": "key", "label": "Metric", "type": "key",
                 "default": ""},
                {"name": "bins", "label": "Bins", "type": "number", "default": 20}]},
    {"type": "parallel", "title": "Parallel coordinates",
     "description": "Runs as lines across several summary fields.",
     "fields": [{"name": "keys", "label": "Fields", "type": "keys",
                 "default": []}]},
    {"type": "heatmap", "title": "Grid heatmap",
     "description": "Counts of rows per value pair in a stored table; two columns, default the first two.",
     "fields": [{"name": "kind", "label": "Table", "type": "text",
                 "default": ""},
                {"name": "x", "label": "x column", "type": "text", "default": ""},
                {"name": "y", "label": "y column", "type": "text", "default": ""}]},
    {"type": "table", "title": "Table",
     "description": "A stored CSV table, for example a candidate list.",
     "fields": [{"name": "kind", "label": "Table", "type": "text",
                 "default": ""},
                {"name": "limit", "label": "Rows", "type": "number", "default": 200}]},
    {"type": "run_table", "title": "Run table",
     "description": "Every run in the project with summary columns.",
     "fields": []},
    {"type": "log_tail", "title": "Log tail",
     "description": "Tail of a run log or a project-level log.",
     "fields": [{"name": "name", "label": "Log", "type": "text",
                 "default": "train"},
                {"name": "lines", "label": "Lines", "type": "number",
                 "default": 200}]},
    {"type": "markdown", "title": "Markdown",
     "description": "Free text notes.",
     "fields": [{"name": "text", "label": "Text", "type": "textarea",
                 "default": "Notes"}]},
    {"type": "gantt", "title": "Session timeline",
     "description": "Sessions on a time axis with their terminal state.",
     "fields": []},
    {"type": "lineage", "title": "Lineage",
     "description": "Runs in queue order with their state and progress.",
     "fields": []},
    {"type": "alert_lane", "title": "Alert lane",
     "description": "Alerts the flows sent, whether the hook answered, and why not.",
     "fields": [{"name": "limit", "label": "Rows", "type": "number", "default": 40}]},
    {"type": "cloud3d", "title": "3D scatter",
     "description": "Steps (or whole runs) as points in a rotating metric space.",
     "fields": [
         {"name": "mode", "label": "One point per", "type": "select",
          "options": ["steps", "runs"], "default": "steps"},
         {"name": "x", "label": "x metric", "type": "key", "default": ""},
         {"name": "y", "label": "y metric", "type": "key", "default": ""},
         {"name": "z", "label": "z metric", "type": "key", "default": ""},
         {"name": "color", "label": "Colour by (optional)", "type": "key",
          "default": ""},
     ]},
    {"type": "model3d", "title": "3D model",
     "description": "A logged 3D asset. Molecular structures render in Mol*, meshes in three.js; the media type decides unless format overrides it.",
     "fields": [
         {"name": "key", "label": "Media key", "type": "text",
          "default": "model"},
         {"name": "format", "label": "Render as", "type": "select",
          "options": ["auto", "molecule", "mesh"], "default": "auto"},
     ]},
    {"type": "media", "title": "Media",
     "description": "Images logged against a run.",
     "fields": [{"name": "key", "label": "Media key", "type": "text",
                 "default": "figure"}]},
]

# A new project gets three panels that work with any metric names: the run
# summary, a line chart of whatever it plots first, and the run list.
DEFAULT_LAYOUT = {
    "name": "default",
    "title": "Overview",
    "panels": [
        {"id": "stats", "panel": "stat", "x": 0, "y": 0, "w": 12, "h": 2,
         "config": {}},
        {"id": "metrics", "panel": "line", "x": 0, "y": 2, "w": 8, "h": 4,
         "config": {}},
        {"id": "runs", "panel": "run_table", "x": 8, "y": 2, "w": 4, "h": 4,
         "config": {}},
        {"id": "log", "panel": "log_tail", "x": 0, "y": 6, "w": 12, "h": 3,
         "config": {"name": "train", "lines": 200}},
    ],
}

# The post-train lineage view, kept as a preset so the generic defaults stay
# free of one pipeline's metric names.
SPICE_LAYOUT = {
    "name": "default",
    "title": "Overview",
    "panels": [
        {"id": "stats", "panel": "stat", "x": 0, "y": 0, "w": 12, "h": 2,
         "config": {"stats": [
             {"label": "Best Q", "key": "best_q", "hint": "b_q_mean"},
             {"label": "Last Q", "key": "last_q", "hint": "latest measured"},
             {"label": "Survivors", "key": "last_survivors", "hint": "n_survivors"},
             {"label": "Episodes", "key": "episodes", "hint": "progress"},
             {"label": "Path-B", "key": "pathb_n", "hint": "candidates"},
         ]}},
        {"id": "q", "panel": "line", "x": 0, "y": 2, "w": 8, "h": 4,
         "config": {"keys": ["b_q_mean", "site_q_mean", "fit_best"]}},
        {"id": "surv", "panel": "line", "x": 8, "y": 2, "w": 4, "h": 4,
         "config": {"keys": ["n_survivors"]}},
        {"id": "env", "panel": "line", "x": 0, "y": 6, "w": 6, "h": 4,
         "config": {"keys": ["env_ph", "env_temp", "env_ionic"]}},
        {"id": "cov", "panel": "heatmap", "x": 6, "y": 6, "w": 6, "h": 4,
         "config": {"kind": "coverage", "x": "ph", "y": "temp"}},
        {"id": "pathb", "panel": "table", "x": 0, "y": 10, "w": 7, "h": 4,
         "config": {"kind": "pathb", "limit": 200}},
        {"id": "log", "panel": "log_tail", "x": 7, "y": 10, "w": 5, "h": 4,
         "config": {"name": "train", "lines": 200}},
    ],
}


PRESETS = [
    {"kind": "generic", "label": "Generic metrics",
     "description": "Lines, tables and the run summary for whatever the run publishes."},
    {"kind": "spice-posttrain", "label": "SPICE post-train",
     "description": "Episode, Path-B and coverage panels for the SPICE post-train state directory."},
]


def catalog() -> list[dict]:
    return PANELS


def presets() -> list[dict]:
    return json.loads(json.dumps(PRESETS))


def default_layout(kind: str = "") -> dict:
    doc = SPICE_LAYOUT if kind == "spice-posttrain" else DEFAULT_LAYOUT
    return json.loads(json.dumps(doc))