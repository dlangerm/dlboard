"""
A chart of how many metrics' values spread at each step of a run, in groups of them if they are told how to group.

Drawn as a median line between the quartiles, inside the band the extremes make (`_band_figure.py`). The tooltip gives
each line's median at the step under it, and for the line hovered how many metrics logged a value there and which were the lowest and the highest, so a
band over thousands of metrics still points at the ones to look at.
"""

from __future__ import annotations

import typing

import dash_mantine_components as dmc
import pandas as pd
from pydantic import BaseModel, Field

from dlboard import models
from dlboard.plugins.charts._band_figure import (
    BandLines,
    SpreadOf,
    bands_in,
    draw_bands,
    how_drawn,
    run_names,
    serve_bands,
)
from dlboard.plugins.charts._empty_chart import nothing_logged
from dlboard.plugins.charts._legend import Legend

if typing.TYPE_CHECKING:
    from dash import Dash


class SeriesBandSettings(BaseModel, frozen=True, extra="forbid", use_attribute_docstrings=True):
    """Series band settings."""

    metrics: models.NamePatternList = Field(default_factory=list)
    """The metrics whose values are spread: names, and patterns (`layer_*/grad_norm`, `accuracy/#,#/*`) for many at once."""
    group_by: typing.Annotated[int | None, models.DISPLAY_SECTION] = Field(default=None, ge=0)
    """Which `*` or `#` of the pattern (0 for the first) names the group a metric is in, so `accuracy/#,#/*` grouped by 2 is a band for each class. Leave blank for one band over every metric."""
    grid: typing.Annotated[int, models.DISPLAY_SECTION] = Field(default=32, ge=2, le=64)
    """At most this many steps are drawn, fewer over thousands of metrics, which cost a read each. The grid is as fine as that allows, and always ends on a run's last step."""
    runs: typing.Annotated[int, models.DISPLAY_SECTION] = Field(default=1, ge=1, le=3)
    """How many of the panel's newest runs are drawn. Each one costs a read of every metric the band spreads over."""
    show_mean: typing.Annotated[bool, models.DISPLAY_SECTION] = False
    """Draw the mean as a thinner dotted line beside the median. Across metrics of different scales it follows the largest."""
    legend: typing.Annotated[Legend, models.DISPLAY_SECTION] = Legend.AUTO
    """"auto" draws one when there are groups, naming each by its color and each run by its dash; a run alone is keyed by the run table and named by the tooltip."""
    max_groups: typing.Annotated[int, models.ADVANCED_SECTION] = Field(
        default=12, ge=1, le=24, title="Max groups (Group by)"
    )
    """The most groups drawn, by their names in order: each is a band for each run, and more are unreadable."""
    height: typing.Annotated[int, models.DISPLAY_SECTION] = 300
    width: typing.Annotated[int | None, models.DISPLAY_SECTION] = Field(default=None)
    """Overall chart width in px. Leave blank to size it automatically from height."""


def _request(parameters: SeriesBandSettings) -> models.SeriesBandRequest:
    return models.SeriesBandRequest(
        patterns=frozenset(parameters.metrics),
        grid=parameters.grid,
        runs=parameters.runs,
        group_by=() if parameters.group_by is None else (parameters.group_by,),
        max_groups=parameters.max_groups,
    )


def _note(lines: BandLines) -> dmc.Text:
    """What the chart is of: how many metrics (the most a group logged at a step, summed), and how it draws them."""
    most: dict[str, int] = {}
    for (_, group), rows in lines.items():
        most[group] = max(most.get(group, 0), *(band.count for band in rows))
    groups = f" in {len(most)} groups" if len(most) > 1 else ""
    return dmc.Text(
        f"{sum(most.values()):,} metrics{groups}, {how_drawn(len(lines), SpreadOf.METRICS)}",
        size="xs",
        c="dimmed",
    )


class SeriesBandChart(
    models.ChartType[SeriesBandSettings, pd.DataFrame, dmc.Stack], frozen=True, extra="forbid"
):
    """The spread of many metrics' values at each step: a median line between quartiles, inside the extremes."""

    name: typing.ClassVar[str] = "series_band"

    @typing.override
    @classmethod
    def parameter_type(cls) -> type[SeriesBandSettings]:
        return SeriesBandSettings

    @classmethod
    @typing.override
    def render(cls, parameters: SeriesBandSettings, dataframe: pd.DataFrame) -> dmc.Stack:
        return cls.render_in(parameters, dataframe, models.DEFAULT_RENDER_CONTEXT)

    @classmethod
    @typing.override
    def render_in(
        cls, parameters: SeriesBandSettings, dataframe: pd.DataFrame, context: models.RenderContext
    ) -> dmc.Stack:
        title = ", ".join(parameters.metrics)
        lines = bands_in(dataframe, _request(parameters).column)
        if not lines:
            return nothing_logged(title)
        # The colors are the groups' when there are several (`_band_figure`), which the run table does not key.
        grouped = len({group for _, group in lines}) > 1
        return draw_bands(
            lines,
            run_names(dataframe),
            title=title,
            identity=(context.chart_id, parameters),
            height=parameters.height,
            legend=parameters.legend.drawn(needed=grouped),
            spread_of=SpreadOf.METRICS,
            notes=[_note(lines)],
            show_mean=parameters.show_mean,
        )

    @classmethod
    @typing.override
    def data_request(cls, parameters: SeriesBandSettings) -> models.DataRequest:
        # The spread is read in place of the metrics themselves, so the panel reads none of them for this chart.
        return models.DataRequest(series=frozenset({_request(parameters)} if parameters.metrics else ()))

    @classmethod
    @typing.override
    def natural_width(cls, parameters: SeriesBandSettings) -> int:
        return parameters.width or round(parameters.height * 16 / 9)

    @classmethod
    @typing.override
    def field_column_kinds(cls) -> dict[str, models.ColumnKind]:
        return {"metrics": models.ColumnKind.METRIC}


def plug(app: Dash) -> None:
    """Plugin: registers this chart type, the step that gives its figures the theme's colors, and its tooltip."""
    SeriesBandChart.register(allow_override=True)
    serve_bands(app)
