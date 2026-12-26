"""How much of what was logged of a metric a chart reads (`MetricReduction`)."""

from __future__ import annotations

from pydantic import PositiveInt
from pydantic_settings import BaseSettings, SettingsConfigDict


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
