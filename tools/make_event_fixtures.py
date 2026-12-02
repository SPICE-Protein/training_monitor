# SPDX-License-Identifier: AGPL-3.0-or-later

"""Regenerate the TensorBoard fixtures under tests/fixtures/tensorboard.

The frameworks write these files themselves (PyTorch SummaryWriter,
Lightning TensorBoardLogger, HuggingFace Trainer), so a reader bug that only
shows up against a real producer fails a test. They do not come from this
repository's proto writer.

Run it with an interpreter that has torch, lightning and transformers:

    python tools/make_event_fixtures.py

The fixtures are checked in. Regenerating changes event file names (they
carry a timestamp), which is why the tests only assert contents.
"""
from __future__ import annotations

import os
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "fixtures", "tensorboard")


def reset(path: str) -> str:
    if os.path.isdir(path):
        shutil.rmtree(path)
    os.makedirs(path, exist_ok=True)
    return path


def torch_fixture() -> None:
    from torch.utils.tensorboard import SummaryWriter

    out = reset(os.path.join(OUT, "torch", "run-a"))
    writer = SummaryWriter(log_dir=out)
    for step in range(1, 6):
        writer.add_scalar("loss", 1.0 / step, step)
        writer.add_scalar("accuracy", step / 10.0, step)
    writer.add_hparams({"lr": 0.001, "batch_size": 32}, {"hparam/loss": 0.2},
                       run_name=".")
    writer.close()


def lightning_fixture() -> None:
    from lightning.pytorch.loggers import TensorBoardLogger

    out = reset(os.path.join(OUT, "lightning"))
    logger = TensorBoardLogger(save_dir=out, name="run-lt", version=0)
    for step, value in enumerate((0.9, 0.6, 0.4)):
        logger.log_metrics({"train/loss": value, "val/loss": value + 0.2},
                           step=step)
    logger.save()
    logger.finalize("success")


def huggingface_fixture() -> None:
    import torch
    from torch.utils.data import Dataset
    from transformers import (BertConfig, BertForSequenceClassification,
                              Trainer, TrainingArguments)

    class Tiny(Dataset):
        def __len__(self) -> int:
            return 4

        def __getitem__(self, index: int):
            return {"input_ids": torch.tensor([index % 5 + 1] * 4),
                    "attention_mask": torch.ones(4, dtype=torch.long),
                    "labels": torch.tensor(index % 2)}

    out = reset(os.path.join(OUT, "huggingface", "run-hf"))
    # transformers 5 dropped TrainingArguments.logging_dir; its callback reads
    # this env var (and otherwise nests under output_dir/../runs).
    os.environ["TENSORBOARD_LOGGING_DIR"] = out
    config = BertConfig(vocab_size=32, hidden_size=8, num_hidden_layers=1,
                        num_attention_heads=2, intermediate_size=16)
    model = BertForSequenceClassification(config)
    args = TrainingArguments(
        output_dir=os.path.join(out, "trainer"),
        report_to=["tensorboard"],
        logging_steps=1,
        num_train_epochs=1,
        per_device_train_batch_size=2,
        save_strategy="no",
        use_cpu=True,
        disable_tqdm=True,
        data_seed=1234,
        seed=1234,
    )
    Trainer(model=model, args=args, train_dataset=Tiny()).train()
    shutil.rmtree(os.path.join(out, "trainer"), ignore_errors=True)


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    torch_fixture()
    lightning_fixture()
    huggingface_fixture()
    print("wrote", OUT)


if __name__ == "__main__":
    main()
