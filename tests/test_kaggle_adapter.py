# SPDX-License-Identifier: AGPL-3.0-or-later

"""A host without the `kaggle` package still versions the state dataset."""

from spice_monitor.adapters.base import AdapterError
from spice_monitor.adapters.kaggle import KaggleAdapter


def test_version_state_falls_back_to_the_cli_without_the_package(
        tmp_path, monkeypatch):
    adapter = KaggleAdapter("owner/kernel", state_dataset="owner/state",
                            kaggle_bin="/bin/true")
    monkeypatch.setattr(
        adapter, "_python_api",
        lambda: (_ for _ in ()).throw(
            AdapterError("kaggle package is not installed")))
    calls = []
    monkeypatch.setattr(adapter, "_cli",
                        lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(adapter, "wait_state_visible", lambda started: None)

    adapter.version_state(str(tmp_path), "3bh0: session 2 start")

    assert calls == [(("datasets", "version", "-p", str(tmp_path),
                       "-m", "3bh0: session 2 start", "-d"),
                      {"proxy": True})]


def test_a_cancelled_kernel_is_terminal(monkeypatch):
    """Kaggle says cancel_acknowledged, which has no "canceled" in it.

    Left as "unknown" the executor polls the session until its 2x budget
    timeout, and the refill queue sits behind it the whole time.
    """
    from spice_monitor.adapters.base import TERMINAL, normalize_status

    for raw in ("KernelWorkerStatus.CANCEL_ACKNOWLEDGED",
                "CANCEL_ACKNOWLEDGED",
                "KernelWorkerStatus.CANCEL_REQUESTED",
                "cancelled", "canceled"):
        assert normalize_status(raw) == "canceled", raw

    assert "canceled" in TERMINAL
    assert normalize_status("KernelWorkerStatus.COMPLETE") == "complete"
    assert normalize_status("KernelWorkerStatus.RUNNING") == "running"
    assert normalize_status("KernelWorkerStatus.QUEUED") == "queued"
    assert normalize_status("KernelWorkerStatus.ERROR") == "error"
