# SPDX-License-Identifier: AGPL-3.0-or-later

"""Where a job should run.

Progression (the run DAG and the flow document) decides *what* happens next.
Placement decides *where* the next session goes: which adapter, at what cost,
and after how much queueing. Keeping the two apart means a sweep can change
hardware without touching the flow that reacts to its results.

Candidates come from `projects.config["placements"]`. A project that lists
none gets exactly one candidate built from its `adapter`/`exec` block, so an
old project keeps working unchanged. Cost estimates are advisory: a caller
can pass a budget and get `None` back rather than a job that overspends.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

# What each built-in adapter can do. A candidate may narrow this set but not
# claim more than its adapter implements.
DEFAULT_CAPABILITIES = {
    "none": frozenset(),
    "colab": frozenset({"push", "status", "output", "logs", "cancel"}),
    "kaggle": frozenset({"push", "status", "output", "logs", "state"}),
    "local": frozenset({"push", "status", "output", "logs"}),
    "slurm": frozenset({"push", "status", "output", "logs", "cancel"}),
}


@dataclass
class Candidate:
    adapter: str
    label: str = ""
    cost_per_hour: float = 0.0
    capacity: int = 1
    queue: int = 0
    max_hours: float | None = None
    capabilities: frozenset[str] = field(default_factory=frozenset)
    exec: dict = field(default_factory=dict)


def _number(value, default, cast=float):
    try:
        out = cast(value)
    except (TypeError, ValueError):
        return default
    return out


def _candidate(raw: dict, fallback_exec: dict) -> Candidate:
    adapter = str(raw.get("adapter") or "none")
    declared = raw.get("capabilities")
    if declared is None:
        caps = DEFAULT_CAPABILITIES.get(adapter, frozenset())
    else:
        caps = frozenset(str(item) for item in declared)
    exec_block = dict(fallback_exec)
    exec_block.update(raw.get("exec") or {})
    max_hours = raw.get("max_hours", exec_block.get("max_hours"))
    return Candidate(
        adapter=adapter,
        label=str(raw.get("label") or adapter),
        cost_per_hour=max(0.0, _number(raw.get("cost_per_hour"), 0.0)),
        capacity=max(1, _number(raw.get("capacity"), 1, int)),
        queue=max(0, _number(raw.get("queue"), 0, int)),
        max_hours=None if max_hours in (None, "") else _number(max_hours, 0.0),
        capabilities=caps,
        exec=exec_block,
    )


def candidates(config: dict) -> list[Candidate]:
    """Declared candidates, or the project's single adapter as a fallback."""
    config = config or {}
    declared = config.get("placements") or []
    fallback_exec = config.get("exec") or {}
    if declared:
        return [_candidate(item, fallback_exec) for item in declared
                if isinstance(item, dict)]
    return [_candidate({"adapter": config.get("adapter", "none")}, fallback_exec)]


def load(candidate: Candidate) -> float:
    """Queue depth per slot. Two queued jobs on four slots beat one on one."""
    return candidate.queue / max(1, candidate.capacity)


def estimate(candidate: Candidate, hours: float) -> dict:
    hours = max(0.0, _number(hours, 0.0))
    return {
        "hours": hours,
        "cost": round(hours * candidate.cost_per_hour, 4),
        # Jobs ahead of this one, divided across the slots that serve them,
        # each assumed to occupy a slot for `hours` (the caller's own budget).
        "wait_hours": round(candidate.queue * hours / max(1, candidate.capacity), 4),
    }


def eligible(candidate: Candidate, need: set[str] | frozenset[str] = frozenset(),
             hours: float = 0.0, budget: float | None = None) -> tuple[bool, str]:
    if candidate.adapter == "none":
        return False, "watch only"
    missing = set(need) - set(candidate.capabilities)
    if missing:
        return False, f"missing capabilities: {', '.join(sorted(missing))}"
    if candidate.capacity < 1:
        return False, "no capacity"
    if candidate.max_hours is not None and hours > candidate.max_hours:
        return False, f"session of {hours:g}h exceeds the {candidate.max_hours:g}h limit"
    cost = estimate(candidate, hours)["cost"]
    if budget is not None and cost > budget:
        return False, f"estimated cost {cost:g} exceeds the budget {budget:g}"
    return True, ""


def ranked(config: dict, need: set[str] | frozenset[str] = frozenset(),
           hours: float = 0.0, budget: float | None = None) -> list[dict]:
    """Every candidate with its estimate, cheapest first among the eligible."""
    rows = []
    for candidate in candidates(config):
        ok, reason = eligible(candidate, need, hours, budget)
        row = asdict(candidate)
        row["capabilities"] = sorted(candidate.capabilities)
        row.update(estimate(candidate, hours))
        row["eligible"] = ok
        row["reason"] = reason
        rows.append(row)
    rows.sort(key=lambda row: (not row["eligible"], row["wait_hours"],
                               row["cost"], row["label"]))
    return rows


def choose(config: dict, need: set[str] | frozenset[str] = frozenset(),
           hours: float = 0.0, budget: float | None = None) -> dict | None:
    for row in ranked(config, need, hours, budget):
        if row["eligible"]:
            return row
    return None


def resolve(config: dict, need: set[str] | frozenset[str] = frozenset(),
            hours: float = 0.0, budget: float | None = None) -> dict | None:
    """The placement to execute on, or None when the project lists none.

    A project without a `placements` block keeps using its single `adapter`
    and `exec`, so old configs behave exactly as before. Once a project does
    list candidates, an empty result means no candidate can take this
    session, and the caller must refuse it rather than silently fall back to
    hardware the project meant to rule out.
    """
    if not (config or {}).get("placements"):
        return None
    return choose(config, need, hours, budget)