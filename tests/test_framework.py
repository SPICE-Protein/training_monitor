# SPDX-License-Identifier: AGPL-3.0-or-later

"""Framework callbacks, tested without installing any framework.

Each factory imports its framework lazily, so the tests put a stand-in
module into `sys.modules` and check the translation only.
"""

import sys
import types

from spice_monitor.client import framework, spice_track


class FakeRun:
    def __init__(self):
        self.points = []
        self.configs = []
        self.states = []

    def log(self, step, metrics=None):
        self.points.append((float(step), dict(metrics or {})))

    def log_config(self, config):
        self.configs.append(dict(config))
        return True

    def finish(self, state="finished"):
        self.states.append(state)


def _module(name, **attrs):
    mod = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    return mod


def _fake_lightning(monkeypatch):
    class Logger:
        @property
        def save_dir(self):
            return None

    loggers = _module("lightning.pytorch.loggers", Logger=Logger)
    pytorch = _module("lightning.pytorch", loggers=loggers)
    root = _module("lightning", pytorch=pytorch)
    monkeypatch.setitem(sys.modules, "lightning", root)
    monkeypatch.setitem(sys.modules, "lightning.pytorch", pytorch)
    monkeypatch.setitem(sys.modules, "lightning.pytorch.loggers", loggers)


def test_lightning_logger_forwards_metrics_params_and_finish(monkeypatch):
    _fake_lightning(monkeypatch)
    run = FakeRun()
    logger = framework.lightning_logger(run, name="spice", version="v1")
    assert (logger.name, logger.version, logger.save_dir) == ("spice", "v1", "")
    logger.log_hyperparams({"lr": 1e-3, "batch": 64})
    logger.log_metrics({"train/loss": 0.5, "note": "text",
                        "nan": float("nan"), "flag": True}, step=7)
    logger.finalize("failed")
    assert run.configs == [{"lr": 1e-3, "batch": 64}]
    assert run.points == [(7.0, {"train/loss": 0.5})]
    assert run.states == ["failed"]


def test_hf_callback_logs_at_the_global_step(monkeypatch):
    class TrainerCallback:
        pass

    monkeypatch.setitem(sys.modules, "transformers",
                        _module("transformers", TrainerCallback=TrainerCallback))
    run = FakeRun()
    callback = framework.hf_callback(run)
    state = types.SimpleNamespace(global_step=12)
    callback.on_log(None, state, None,
                    logs={"loss": 0.25, "epoch": 0.5, "text": "x"})
    callback.on_train_end(None, state, None)
    assert run.points == [(12.0, {"loss": 0.25, "epoch": 0.5})]
    assert run.states == ["finished"]


def test_keras_callback_logs_one_point_per_epoch(monkeypatch):
    class Callback:
        pass

    callbacks = _module("tensorflow.keras.callbacks", Callback=Callback)
    keras = _module("tensorflow.keras", callbacks=callbacks)
    tensorflow = _module("tensorflow", keras=keras)
    monkeypatch.setitem(sys.modules, "tensorflow", tensorflow)
    monkeypatch.setitem(sys.modules, "tensorflow.keras", keras)
    monkeypatch.setitem(sys.modules, "tensorflow.keras.callbacks", callbacks)
    run = FakeRun()
    callback = framework.keras_callback(run)
    callback.on_epoch_end(0, {"loss": 1.0, "accuracy": 0.6})
    callback.on_epoch_end(1, {"loss": float("inf")})
    callback.on_train_end()
    assert run.points == [(1.0, {"loss": 1.0, "accuracy": 0.6})]
    assert run.states == ["finished"]


def test_paddle_callback_logs_batches_eval_and_finish(monkeypatch):
    class Callback:
        pass

    callbacks = _module("paddle.callbacks", Callback=Callback)
    paddle = _module("paddle", callbacks=callbacks)
    monkeypatch.setitem(sys.modules, "paddle", paddle)
    monkeypatch.setitem(sys.modules, "paddle.callbacks", callbacks)
    run = FakeRun()
    callback = framework.paddle_callback(run)
    callback.on_train_batch_end(0, {"loss": [0.9], "acc": [0.1], "note": "x"})
    callback.on_epoch_begin(3)
    callback.on_eval_end({"loss": 0.4, "acc": [0.8]})
    callback.on_train_end()
    assert run.points == [(1.0, {"train/loss": 0.9, "train/acc": 0.1}),
                          (3.0, {"eval/loss": 0.4, "eval/acc": 0.8})]
    assert run.states == ["finished"]


def test_log_config_merges_with_what_init_sent():
    run = spice_track.Run.__new__(spice_track.Run)
    run._base = "/api/v1/projects/p"
    run.settings = types.SimpleNamespace(run="r", display_name="r", tags=[])
    run.transport = object()
    run._config = {"lr": 1e-3}
    sent = []
    run._post = lambda path, body: sent.append((path, body)) or True
    assert run.log_config({"batch": 64})
    assert sent[0][1]["config"] == {"lr": 1e-3, "batch": 64}
    assert run._config == {"lr": 1e-3, "batch": 64}
    assert run.log_config({"lr": 3e-4})
    assert sent[1][1]["config"] == {"lr": 3e-4, "batch": 64}