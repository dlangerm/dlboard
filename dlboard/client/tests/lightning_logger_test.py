"""`lightning_logger.py`: dlboard's logger (`_logger_core.py`) as one of the unified `lightning` package's loggers."""

from __future__ import annotations

from typing import TYPE_CHECKING

import lightning as L  # noqa: N812 -- as Lightning's own docs import it
import pytest
from lightning.pytorch.callbacks import ModelCheckpoint
from lightning.pytorch.demos.boring_classes import BoringModel

from dlboard import models
from dlboard.client.artifacts.file import File
from dlboard.client.lightning_logger import DLBoardLogger

if TYPE_CHECKING:
    from pathlib import Path

    from dlboard.client.tests.conftest import FakeAPI, FakeShipper


@pytest.mark.filterwarnings(
    "ignore::lightning.fabric.utilities.warnings.PossibleUserWarning",
    r"ignore:.isinstance\(treespec, LeafSpec\).:FutureWarning",
)
def test_a_lightning_trainer_logs_through_it(
    fake_api: FakeAPI, shippers: list[FakeShipper], tmp_path: Path
) -> None:
    """
    `lightning.pytorch` is `pytorch_lightning` under another name, and a type checker holds the two apart: a
    `pytorch_lightning` logger is no logger to `lightning`'s `Trainer` (#993). This one is, and its checkpoints upload.
    """
    del fake_api
    logger = DLBoardLogger(project_id=1, experiment_id=None, log_model="all")
    _metrics, artifacts = shippers

    L.Trainer(
        max_epochs=2,
        limit_train_batches=2,
        limit_val_batches=0,
        accelerator="cpu",
        logger=logger,
        callbacks=[ModelCheckpoint(dirpath=tmp_path / "ckpts", save_top_k=-1)],
        default_root_dir=tmp_path,
        enable_progress_bar=False,
        enable_model_summary=False,
    ).fit(BoringModel())

    uploaded = [artifact for batch in artifacts.items for artifact in batch if isinstance(artifact, File)]
    assert sorted(f.key for f in uploaded) == [
        "checkpoints/epoch=0-step=2.ckpt",
        "checkpoints/epoch=1-step=4.ckpt",
    ]
    assert logger._run.status is models.RunStatus.FINISHED
