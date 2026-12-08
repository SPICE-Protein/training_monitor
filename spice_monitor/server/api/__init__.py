# SPDX-License-Identifier: AGPL-3.0-or-later

"""The v1 HTTP API, one module per resource.

`router` is the single mount point for `app.include_router`. Modules are added
in the order their routes appear in the old single-file API, so a static path
still wins over a parameterised one where the two could collide.

A handful of names are re-exported here because the app and the scheduler use
them directly: `start_job` and `_start_runner` from `jobs`, `_project` from
`access`, and the ingest models from `schemas`.
"""
from __future__ import annotations

from fastapi import APIRouter

from . import (administration, alerts, artifacts, authentication, batch,
               cluster_keys, compute, datasets, execution, files, flows, git,
               imports, layouts, llm, notifications, organisations,
               panel_catalog, profiles, projects, reports, run_graphs, runs,
               serving, smtp, storage, sweeps, tasks)
from . import jobs
from .access import _project
from .jobs import _start_runner, _track_task, start_job
from .runs import MEDIA_MAX_BYTES
from .schemas import HeartbeatIn, IngestIn

router = APIRouter(prefix="/api/v1")
for module in (authentication, administration, batch, cluster_keys, compute, smtp,
               storage, alerts, organisations, profiles, projects, files, git,
               tasks, runs, imports, llm, notifications, panel_catalog,
               execution, layouts, flows, run_graphs, artifacts, reports,
               datasets, sweeps, serving):
    router.include_router(module.router)

__all__ = ["router", "start_job", "_start_runner", "_track_task", "_project",
           "IngestIn", "HeartbeatIn", "MEDIA_MAX_BYTES", "jobs"]
