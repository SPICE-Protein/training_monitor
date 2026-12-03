# SPDX-License-Identifier: AGPL-3.0-or-later

"""The adapter contract.

An adapter knows how to start a remote session, ask how it is doing, pull its
output and stop it. The executor owns the policy; the adapter owns the
platform. Adding a platform means writing one of these and registering it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

TERMINAL = {"complete", "error", "canceled"}
ACTIVE = {"running", "queued", "pending"}


class AdapterError(RuntimeError):
    pass


@dataclass
class JobSpec:
    """What to run. `extra` carries platform settings from the project config."""
    run_key: str = ""
    max_steps: int = 40
    max_hours: float = 10.5
    extra: dict = field(default_factory=dict)
    env: dict | None = None

    @property
    def max_episodes(self) -> int:
        """The SPICE-era name for `max_steps`."""
        return self.max_steps


@runtime_checkable
class Adapter(Protocol):
    name: str
    capabilities: frozenset[str]

    def probe(self) -> dict: ...
    def push(self, spec: JobSpec) -> str: ...
    def status(self, external_id: str = "") -> str: ...
    def output(self, external_id: str, pattern: str, dest: str) -> list[str]: ...
    def logs(self, external_id: str = "") -> str: ...
    def cancel(self, external_id: str = "") -> None: ...


def normalize_status(raw: str) -> str:
    """Map platform wording onto the four words the executor understands."""
    text = (raw or "").lower()
    # Kaggle walks a cancelled kernel through cancel_requested and then
    # cancel_acknowledged. Neither string contains "canceled", so matching the
    # stem is what keeps a cancelled session from being polled as "unknown"
    # until the session timeout runs out.
    if "cancel" in text:
        return "canceled"
    for word in ("error", "failed", "complete", "running", "queued", "pending"):
        if word in text:
            return word
    return "unknown"