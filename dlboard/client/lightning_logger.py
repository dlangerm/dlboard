"""dlboard's logger for the unified `lightning` package (`import lightning as L`); `dlboard_logger` is for `pytorch_lightning`."""

from lightning.pytorch.loggers import Logger

from dlboard.client._logger_core import DLBoardLoggerCore, DLBoardLoggerSettings
from dlboard.client.run import DEFAULT_EXPERIMENT_NAME

__all__ = ["DEFAULT_EXPERIMENT_NAME", "DLBoardLogger", "DLBoardLoggerSettings"]


class DLBoardLogger(DLBoardLoggerCore, Logger):
    """dlboard's logger (`DLBoardLoggerCore`), as one of `lightning`'s loggers."""
