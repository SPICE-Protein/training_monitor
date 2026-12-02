# SPDX-License-Identifier: AGPL-3.0-or-later

"""Reading and expanding a sweep's declared search space."""
from __future__ import annotations

import math
import random

MAX_TRIALS = 500
MAX_PARAMS = 20
MAX_VALUES = 500
METHODS = ("grid", "random", "bayes", "optuna", "ray", "external")
EXTERNAL = {"optuna", "ray", "external"}
TRIAL_STATES = ("pending", "claimed", "running", "complete", "failed", "canceled")
TERMINAL = {"complete", "failed", "canceled"}
ACTIVE = {"pending", "claimed", "running"}

def _scalar(value, name: str):
    if isinstance(value, (dict, list, tuple)) or value is None:
        raise ValueError(f"parameter {name!r} must hold scalar values")
    if not isinstance(value, (str, int, float, bool)):
        raise ValueError(f"parameter {name!r} holds {type(value).__name__}")
    return value


def _normalise(spec: dict) -> dict:
    if not isinstance(spec, dict):
        raise ValueError("spec must be an object")
    method = str(spec.get("method") or "grid").lower()
    if method not in METHODS:
        raise ValueError(f"method must be one of {', '.join(METHODS)}")
    raw = spec.get("params")
    if not isinstance(raw, dict) or not raw:
        raise ValueError("params must map names to lists of values")
    if len(raw) > MAX_PARAMS:
        raise ValueError(f"a sweep has at most {MAX_PARAMS} parameters")
    params = {}
    for name in sorted(raw):
        values = raw[name] if isinstance(raw[name], list) else [raw[name]]
        if not values:
            raise ValueError(f"parameter {name!r} has no values")
        if len(values) > MAX_VALUES:
            raise ValueError(f"parameter {name!r} has more than {MAX_VALUES} values")
        clean = []
        for value in values:
            scalar = _scalar(value, name)
            if scalar not in clean:
                clean.append(scalar)
        params[str(name)] = clean
    total = math.prod(len(values) for values in params.values())
    command = str(spec.get("command") or "").strip()
    if method in EXTERNAL and not command:
        raise ValueError(f"{method} needs a suggester command")
    budget = spec.get("budget")
    if budget in (None, ""):
        if method == "grid" and total > MAX_TRIALS:
            raise ValueError(
                f"grid expands to {total} trials; give a budget of at most {MAX_TRIALS}")
        budget = min(total, MAX_TRIALS) if method not in EXTERNAL else min(20, MAX_TRIALS)
    try:
        budget = int(budget)
    except (TypeError, ValueError) as exc:
        raise ValueError("budget must be an integer") from exc
    if budget < 1 or budget > MAX_TRIALS:
        raise ValueError(f"budget must be between 1 and {MAX_TRIALS}")
    seed = spec.get("seed", 0)
    try:
        seed = int(seed or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("seed must be an integer") from exc
    objective = spec.get("objective")
    wanted = None
    if isinstance(objective, str) and objective.strip():
        wanted = {"metric": objective.strip(), "goal": "min"}
    elif isinstance(objective, dict) and str(objective.get("metric") or "").strip():
        goal = str(objective.get("goal") or "min").lower()
        wanted = {"metric": str(objective["metric"]).strip(),
                  "goal": goal if goal in ("min", "max") else "min"}
    if method == "bayes" and wanted is None:
        raise ValueError("a bayes sweep needs an objective metric")
    stop = _early_stop(spec.get("early_stop"), wanted)
    prune = _pruning(spec.get("pruning"), wanted)
    halving = _halving(spec.get("halving"), wanted, method)
    if halving and (stop or prune):
        # Both of those compare one objective across every finished trial;
        # a halving sweep's rungs have different budgets, so a comparison
        # across them points the wrong way.
        raise ValueError("choose halving or early_stop/pruning, not both")
    clean = {"method": method, "params": params, "budget": budget,
             "seed": seed, "count": total}
    if wanted:
        clean["objective"] = wanted
    if stop:
        clean["early_stop"] = stop
    if prune:
        clean["pruning"] = prune
    if halving:
        clean["halving"] = halving
    if command:
        clean["command"] = command
    return clean


def _early_stop(raw, objective: dict | None) -> dict | None:
    """Validate the optional stop rule: patience in scored trials and a target."""
    if raw in (None, {}, False):
        return None
    if not isinstance(raw, dict):
        raise ValueError("early_stop must be an object")
    if objective is None:
        raise ValueError("early_stop needs an objective metric to watch")
    try:
        patience = int(raw.get("patience", 5))
    except (TypeError, ValueError) as exc:
        raise ValueError("early_stop.patience must be an integer") from exc
    if not 1 <= patience <= 50:
        raise ValueError("early_stop.patience must be between 1 and 50")
    try:
        delta = float(raw.get("min_delta", 0.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("early_stop.min_delta must be a number") from exc
    if not math.isfinite(delta) or delta < 0:
        raise ValueError("early_stop.min_delta must be a finite, non-negative number")
    clean = {"patience": patience, "min_delta": delta}
    if raw.get("target") not in (None, ""):
        try:
            target = float(raw["target"])
        except (TypeError, ValueError) as exc:
            raise ValueError("early_stop.target must be a number") from exc
        if not math.isfinite(target):
            raise ValueError("early_stop.target must be finite")
        clean["target"] = target
    return clean


def _pruning(raw, objective: dict | None) -> dict | None:
    """Validate the optional live-pruning rule (median pruner)."""
    if raw in (None, {}, False):
        return None
    if not isinstance(raw, dict):
        raise ValueError("pruning must be an object")
    if objective is None:
        raise ValueError("pruning needs an objective metric to compare")
    try:
        min_trials = int(raw.get("min_trials", 2))
    except (TypeError, ValueError) as exc:
        raise ValueError("pruning.min_trials must be an integer") from exc
    if not 1 <= min_trials <= 50:
        raise ValueError("pruning.min_trials must be between 1 and 50")
    try:
        delta = float(raw.get("min_delta", 0.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("pruning.min_delta must be a number") from exc
    if not math.isfinite(delta) or delta < 0:
        raise ValueError("pruning.min_delta must be a finite, non-negative number")
    return {"min_trials": min_trials, "min_delta": delta}


def _halving(raw, objective: dict | None, method: str) -> dict | None:
    """Validate the optional successive-halving scheduler."""
    if raw in (None, {}, False):
        return None
    if not isinstance(raw, dict):
        raise ValueError("halving must be an object")
    if objective is None:
        raise ValueError("halving needs an objective metric")
    if method == "bayes":
        raise ValueError("halving does not combine with bayes; use early_stop")

    def whole(name: str, default: int, low: int, high: int) -> int:
        try:
            value = int(raw.get(name, default))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"halving.{name} must be an integer") from exc
        if not low <= value <= high:
            raise ValueError(f"halving.{name} must be between {low} and {high}")
        return value

    factor = whole("factor", 3, 2, 10)
    return {"factor": factor, "rounds": whole("rounds", 3, 1, 8),
            "start_resource": whole("start_resource", 5, 1, 1_000_000),
            "scale": whole("scale", factor, 2, 10)}


def _decode(index: int, params: dict) -> dict:
    """Mixed-radix index to one combination, first parameter slowest."""
    out, rest = {}, index
    for name, values in params.items():
        rest, digit = divmod(rest, len(values))
        out[name] = values[digit]
    return out


def expand(spec: dict, history: list[dict] | None = None) -> tuple[dict, list[dict]]:
    """Normalised spec and the trial list it stands for."""
    from ...exec import suggest

    clean = _normalise(spec)
    params, budget = clean["params"], clean["budget"]
    total = clean["count"]
    if clean["method"] in EXTERNAL:
        combos = suggest.external(clean["command"], params, history or [],
                                  budget, clean["seed"])
        return clean, combos
    if clean["method"] == "grid":
        indices = list(range(min(budget, total)))
    else:
        # A bayes sweep starts from a few random points and grows one trial
        # at a time through `next_point`, so its budget is the final size.
        size = budget if clean["method"] != "bayes" else min(5, budget)
        rng = random.Random(clean["seed"])
        indices = rng.sample(range(total), min(size, total))
    return clean, [_decode(index, params) for index in indices]
