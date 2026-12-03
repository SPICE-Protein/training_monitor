# SPDX-License-Identifier: AGPL-3.0-or-later

"""Dashboard layout for a SPICE post-train lineage."""

LAYOUT = {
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
