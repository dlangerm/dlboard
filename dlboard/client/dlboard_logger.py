"""dlboard's logger for `pytorch_lightning` (`import pytorch_lightning as pl`); `lightning_logger` is for `lightning`."""

from pytorch_lightning.loggers import Logger

from dlboard.client._logger_core import DLBoardLoggerCore, DLBoardLoggerSettings
from dlboard.client.run import DEFAULT_EXPERIMENT_NAME

__all__ = ["DEFAULT_EXPERIMENT_NAME", "DLBoardLogger", "DLBoardLoggerSettings"]


class DLBoardLogger(DLBoardLoggerCore, Logger):
    """dlboard's logger (`DLBoardLoggerCore`), as one of `pytorch_lightning`'s loggers."""
