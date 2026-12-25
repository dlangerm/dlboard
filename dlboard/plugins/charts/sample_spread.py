"""
A chart of how a metric was spread within each stretch of a run's steps: what it was, its lowest and its highest.

A line chart of a long run goes through the lowest and the highest value of each stretch, which says nothing of
where the others were: this draws their mean between their quartiles, inside the extremes. A value
logged is a sample, or stands for the samples it is the mean of (`models.SampleSummary`).
"""

from __future__ import annotations

import typing

import dash_mantine_components as dmc
import pandas as pd
from pydantic import BaseModel, Field

from dlboard import models
from dlboard.plugins.charts import series_band
from dlboard.plugins.charts._empty_chart import nothing_logged
from dlboard.plugins.charts._grouping import metric_labels, run_names
from dlboard.plugins.charts._left_out import left_out_note
from dlboard.plugins.charts._legend import Legend

if typing.TYPE_CHECKING:
    from dash import Dash


class SampleSpreadSettings(BaseModel, frozen=True, extra="forbid", use_attribute_docstrings=True):
    """Sample spread settings."""

    metrics: models.NamePatternList = Field(default_factory=list)
    """The metrics drawn, each a line per run: names, and patterns (`system/hw.gpu.utilization/gpu#`)."""
    grid: typing.Annotated[int, models.DISPLAY_SECTION] = Field(default=200, ge=2, le=500)
    """At most this many points a line: each is the spread of every sample taken over a stretch of steps."""
    runs: typing.Annotated[int, models.DISPLAY_SECTION] = Field(default=12, ge=1, le=models.MAX_SPREAD_LINES)
    """How many of the panel's newest runs are drawn, at most: fewer with several metrics, to keep to 24 lines."""
    legend: typing.Annotated[Legend, models.DISPLAY_SECTION] = Legend.AUTO
    """"auto" draws one when there are several metrics, naming each by its color and each run by its dash; the lines of one are keyed by the run table and named by the tooltip."""
    max_metrics: typing.Annotated[int, models.ADVANCED_SECTION] = Field(
        default=12, ge=1, le=models.MAX_SPREAD_LINES
    )
    """The most metrics drawn, by name in order: past a dozen they are too many to tell apart."""
    height: typing.Annotated[int, models.DISPLAY_SECTION] = 300
    width: typing.Annotated[int | None, models.DISPLAY_SECTION] = Field(default=None)
    """Overall chart width in px. Leave blank to size it automatically from height."""


def _request(parameters: SampleSpreadSettings) -> models.SampleSpreadRequest:
    return models.SampleSpreadRequest(
        patterns=frozenset(parameters.metrics),
        grid=parameters.grid,
        runs=parameters.runs,
        max_metrics=parameters.max_metrics,
    )


def _labelled(lines: series_band.BandLines, asked: list[str]) -> series_band.BandLines:
    """`lines` with each metric called what a line chart of several calls it, and one metric, the chart's title, nothing."""
    metrics = sorted({metric for _, metric in lines})
    labels = dict(zip(metrics, [""] if len(metrics) == 1 else metric_labels(asked, metrics), strict=True))
    return {(run_id, labels[metric]): bands for (run_id, metric), bands in lines.items()}


def _note(lines: series_band.BandLines) -> dmc.Text:
    """How many samples it draws, and how."""
    values = sum(len(bands) for bands in lines.values())
    samples = sum(band.count for bands in lines.values() for band in bands)
    return dmc.Text(
        f"{samples:,} samples in {values:,} points, {series_band.how_drawn(len(lines), series_band.SpreadOf.SAMPLES)}",
        size="xs",
        c="dimmed",
    )


class SampleSpreadChart(
    models.ChartType[SampleSpreadSettings, pd.DataFrame, dmc.Stack], frozen=True, extra="forbid"
):
    """What a metric was measured at between its logged values: its mean between quartiles, inside the extremes."""

    name: typing.ClassVar[str] = "sample_spread"

    @typing.override
    @classmethod
    def parameter_type(cls) -> type[SampleSpreadSettings]:
        return SampleSpreadSettings

    @classmethod
    @typing.override
    def render(cls, parameters: SampleSpreadSettings, dataframe: pd.DataFrame) -> dmc.Stack:
        return cls.render_in(parameters, dataframe, models.DEFAULT_RENDER_CONTEXT)

    @classmethod
    @typing.override
    def render_in(
        cls, parameters: SampleSpreadSettings, dataframe: pd.DataFrame, context: models.RenderContext
    ) -> dmc.Stack:
        title = ", ".join(parameters.metrics)
        asked = series_band.bands_in(dataframe, _request(parameters).column)
        # A run that is not read has one band, of no samples (`SeriesBand.unread`).
        left_out = [line for line, bands in asked.items() if not any(band.count for band in bands)]
        lines = _labelled(
            {line: bands for line, bands in asked.items() if line not in left_out}, parameters.metrics
        )
        if not lines:
            return nothing_logged(title)
        # The colors are the metrics' when there are several (`series_band.draw_bands`), which the run table does not
        # key.
        several = len({metric for _, metric in lines}) > 1
        return series_band.draw_bands(
            lines,
            run_names(dataframe),
            title=title,
            identity=(context.chart_id, parameters),
            height=parameters.height,
            legend=parameters.legend.drawn(needed=several),
            spread_of=series_band.SpreadOf.SAMPLES,
            notes=[*left_out_note(dataframe, left_out, len(lines), several=several), _note(lines)],
        )

    @classmethod
    @typing.override
    def data_request(cls, parameters: SampleSpreadSettings) -> models.DataRequest:
        # The spread is read in place of the metrics themselves, so the panel reads none of them for this
        # chart.
        return models.DataRequest(spreads=frozenset({_request(parameters)} if parameters.metrics else ()))

    @classmethod
    @typing.override
    def natural_width(cls, parameters: SampleSpreadSettings) -> int:
        return parameters.width or round(parameters.height * 16 / 9)

    @classmethod
    @typing.override
    def field_column_kinds(cls) -> dict[str, models.ColumnKind]:
        return {"metrics": models.ColumnKind.METRIC}


def plug(app: Dash) -> None:
    """Plugin: registers this chart type, and what its bands and their tooltip need of the page."""
    SampleSpreadChart.register(allow_override=True)
    series_band.serve_bands(app)
