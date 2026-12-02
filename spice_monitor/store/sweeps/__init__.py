# SPDX-License-Identifier: AGPL-3.0-or-later

"""Parameter sweeps, expanded once into a queue of trials.

A sweep is a declared search space plus a method. Creation expands it into
concrete rows; from then on every trial has a stable index and is claimed,
run and finished without recomputing the space. The store does not run
anything; claiming a trial is the hand-off point for the executor, a shell
script or a person.
"""
from __future__ import annotations

from .records import create, delete, get, get_by_name, list_sweeps
from .scheduling import claim, maybe_prune_run, next_point, set_trial
from .spec import (ACTIVE, EXTERNAL, MAX_PARAMS, MAX_TRIALS, MAX_VALUES,
                   METHODS, TERMINAL, TRIAL_STATES, expand)

__all__ = [
    "ACTIVE", "EXTERNAL", "MAX_PARAMS", "MAX_TRIALS", "MAX_VALUES",
    "METHODS", "TERMINAL", "TRIAL_STATES", "expand", "create", "delete",
    "get", "get_by_name", "list_sweeps", "claim", "maybe_prune_run",
    "next_point", "set_trial",
]
