"""How much of what was logged of a metric a chart reads (`MetricReduction`)."""

from __future__ import annotations

from pydantic import PositiveInt
from pydantic_settings import BaseSettings, SettingsConfigDict
from structlog.stdlib import get_logger

_log = get_logger(__name__)


class MetricReadSettings(BaseSettings):
    """`DLBOARD_*` environment variables bounding what a chart of whole series reads."""

    model_config = SettingsConfigDict(env_prefix="DLBOARD_")

    max_metric_values: PositiveInt = 500_000
    """
    The most values of one metric a line chart, or a series band of every value, reads, of all its runs
    together: past it, the newest runs that fit are drawn, and the chart says which are not. The newest is always
    drawn, however long it is, and so is any run of few enough values to draw each. What is drawn of a run is made
    of every value it logged. The database reads that many for each metric of a panel, and Postgres reads them
    faster than SQLite. Raise it to draw more long runs at once, lower it to open their charts faster.
    """


class RetiredSettings(BaseSettings):
    """`DLBOARD_*` environment variables that no longer do anything, kept for a release to say so to whoever sets them."""

    model_config = SettingsConfigDict(env_prefix="DLBOARD_")

    sample_metrics_over: str | None = None
    """When a line chart was drawn from a sample of a long series, which none is any more."""
    metric_sample_size: str | None = None
    """How large such a sample was."""


def warn_of_retired_settings() -> None:
    """Log each of `RetiredSettings` that is set, and what took its place."""
    for name in sorted(RetiredSettings().model_fields_set):
        _log.warning(
            f"DLBOARD_{name.upper()} does nothing any more: no chart is drawn from a sample. "
            "DLBOARD_MAX_METRIC_VALUES is what bounds what a chart reads."
        )
