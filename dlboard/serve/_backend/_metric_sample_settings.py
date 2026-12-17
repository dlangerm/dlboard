"""When a line chart reads a sample of a metric's series instead of every value, and how large (`MetricReduction.SAMPLED`)."""

from __future__ import annotations

from pydantic import Field, PositiveInt
from pydantic_settings import BaseSettings, SettingsConfigDict

from dlboard.models import MIN_SAMPLE_SIZE


class MetricSampleSettings(BaseSettings):
    """`DLBOARD_*` environment variables bounding what a line chart reads of a long series."""

    model_config = SettingsConfigDict(env_prefix="DLBOARD_")

    sample_metrics_over: PositiveInt = 40_000
    """
    When to sample: a line chart reads every value of a run's metric while it has at most this many. One with more (a
    system metric of a run of days) is read as a sample of `DLBOARD_METRIC_SAMPLE_SIZE` values instead, which costs the
    same however long the run trained. Raise it to read more series in full, at the cost of reading all of each.
    """
    metric_sample_size: int = Field(default=4_096, ge=MIN_SAMPLE_SIZE)
    """
    How large a sample is: a series past `DLBOARD_SAMPLE_METRICS_OVER` is read as at most this many values, and at least
    half as many, each the newest logged in its span of steps. Raise it for a finer line of a long run, lower it to draw a
    panel of them faster. A line chart (or its panel, or the page) can ask for a size of its own, its "read sample size".
    """

    def of_size(self, sample_size: int | None) -> MetricSampleSettings:
        """
        These limits for a sample of `sample_size` values (`None` for `metric_sample_size`).

        A series no longer than its sample is read whole, so a size past `sample_metrics_over` reads more series in full.
        A size below `MIN_SAMPLE_SIZE` is refused (`ValidationError`), as it is from the environment.
        """
        size = self.metric_sample_size if sample_size is None else sample_size
        return MetricSampleSettings(
            metric_sample_size=size, sample_metrics_over=max(self.sample_metrics_over, size)
        )
