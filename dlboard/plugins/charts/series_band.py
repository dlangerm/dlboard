"""
A chart of how many metrics' values spread at each step of a run, in groups of them if they are told how to group.

Drawn as a median line between the quartiles, inside the band the extremes make. With several lines (groups, or runs)
the bands would bury each other, so a few lines are drawn between their quartiles alone and more as their medians, and
hovering one brings out its bands and fades the rest. The tooltip (`series_band_tooltip.js`) follows the cursor: each line's median at the step
under it, and for the line hovered how many metrics logged a value there and which were the lowest and the highest, so a
band over thousands of metrics still points at the ones to look at.
"""

from __future__ import annotations

import hashlib
import json
import typing
from pathlib import Path

import dash_mantine_components as dmc
import pandas as pd
from dash import html
from pydantic import BaseModel, Field

from dlboard.models import (
    ADVANCED_SECTION,
    DEFAULT_RENDER_CONTEXT,
    DISPLAY_SECTION,
    RUN_NAME_COLUMN,
    ChartType,
    ColumnKind,
    DataRequest,
    MetricColumn,
    NamePatternList,
    RenderContext,
    SeriesBand,
    SeriesBandRequest,
)
from dlboard.plugins.charts._band_traces import nested_band
from dlboard.plugins.charts._chart_title import titled
from dlboard.plugins.charts._chart_tooltip import TOOLTIP_OFFSET, serve_chart_tooltip
from dlboard.plugins.charts._empty_chart import nothing_logged
from dlboard.plugins.charts._run_groups import group_slots
from dlboard.plugins.charts._themed_figure import plotly_layout, register_themed_graphs, themed_graph
from dlboard.plugins.charts.line_chart import LEGEND_MAX_HEIGHT
from dlboard.serve import AssetKind, SeriesDash, series_color, series_dash, serve_asset

if typing.TYPE_CHECKING:
    from dash import Dash

_KIND: typing.Final = "series-band"
"""Its graphs' kind (`themed_graph`)."""

_SCRIPT: typing.Final = Path(__file__).with_name("series_band_tooltip.js")
_STYLES: typing.Final = Path(__file__).with_name("series_band.css")

_FILL_ALPHA: typing.Final = 0.12
"""How opaque the band of extremes is, against the median line drawn over it (the quartiles' band is twice that)."""

_QUARTILES_AT_REST_UP_TO: typing.Final = 4
"""The most lines each drawn between its quartiles while none is hovered (at `_FILL_ALPHA`): more are a blur of bands."""

_KEY_COLOR: typing.Final = "var(--mantine-color-dimmed)"
"""The legend's key to how each run's lines are dashed, when the colors are the groups'."""


def _opaque_to(color: str, opacity: float) -> str:
    """A theme color (`series_color`) at `opacity`, in the form `themed_figure.js` resolves in the browser."""
    return f"{color}/{opacity}"


class SeriesBandSettings(BaseModel, frozen=True, extra="forbid", use_attribute_docstrings=True):
    """Series band settings."""

    metrics: NamePatternList = Field(default_factory=list)
    """The metrics whose values are spread: names, and patterns (`layer_*/grad_norm`, `accuracy/#,#/*`) for many at once."""
    group_by: typing.Annotated[int | None, DISPLAY_SECTION] = Field(default=None, ge=0)
    """Which `*` or `#` of the pattern (0 for the first) names the group a metric is in, so `accuracy/#,#/*` grouped by 2 is a band for each class. Leave blank for one band over every metric."""
    grid: typing.Annotated[int, DISPLAY_SECTION] = Field(default=32, ge=2, le=64)
    """At most this many steps are drawn, fewer over thousands of metrics, which cost a read each. The grid is as fine as that allows, and always ends on a run's last step."""
    runs: typing.Annotated[int, DISPLAY_SECTION] = Field(default=1, ge=1, le=3)
    """How many of the panel's newest runs are drawn. Each one costs a read of every metric the band spreads over."""
    show_mean: typing.Annotated[bool, DISPLAY_SECTION] = False
    """Draw the mean as a thinner dotted line beside the median. Across metrics of different scales it follows the largest."""
    max_groups: typing.Annotated[int, ADVANCED_SECTION] = Field(
        default=12, ge=1, le=24, title="Max groups (Group by)"
    )
    """The most groups drawn, by their names in order: each is a band for each run, and more are unreadable."""
    height: typing.Annotated[int, DISPLAY_SECTION] = 300
    width: typing.Annotated[int | None, DISPLAY_SECTION] = Field(default=None)
    """Overall chart width in px. Leave blank to size it automatically from height."""


class _BandLine(BaseModel, frozen=True, extra="forbid"):
    """
    One median line of the chart, as its tooltip reads it: the spread at each of its steps, and which traces draw it.

    The statistics are columns, a value per step (`SeriesBand`'s). `color` is a theme variable the browser resolves
    (`plotly_colors.js`), and `dash` an SVG dash array, so the tooltip keys each line as the chart draws it.
    """

    label: str
    color: str
    dash: str
    steps: list[int]
    count: list[int]
    minimum: list[float]
    p25: list[float]
    median: list[float]
    p75: list[float]
    maximum: list[float]
    mean: list[float] | None
    """The mean at each step, if the chart draws it."""
    minimum_key: list[str]
    maximum_key: list[str]
    outer: int
    """The trace (an index into the figure's) that fills its band of extremes."""
    inner: int
    """The trace that fills its band of quartiles."""
    strokes: list[int]
    """The traces of its median and its mean: faded while another line is hovered."""


class SeriesBandHover(BaseModel, frozen=True, extra="forbid"):
    """
    What a series band's tooltip (`series_band_tooltip.js`) reads, from its figure's `layout.meta`.

    Among several lines, hovering one fills its bands (extremes at `fill_opacity`, quartiles at twice that) and empties
    the others'; `quartiles_at_rest` says whether each line's quartiles are filled, at `fill_opacity`, while none is.
    A band is shown and hidden by its fill color, not its trace's opacity, which Plotly does not apply to a fill.
    """

    title: str
    offset: int = TOOLTIP_OFFSET
    """How far, in px, the tooltip is drawn from the cursor, as every chart's (`_chart_tooltip.py`)."""
    fill_opacity: float
    quartiles_at_rest: bool
    lines: list[_BandLine]


def _request(parameters: SeriesBandSettings) -> SeriesBandRequest:
    return SeriesBandRequest(
        patterns=frozenset(parameters.metrics),
        grid=parameters.grid,
        runs=parameters.runs,
        group_by=() if parameters.group_by is None else (parameters.group_by,),
        max_groups=parameters.max_groups,
    )


def _bands(dataframe: pd.DataFrame, column: str) -> dict[tuple[int, str], list[SeriesBand]]:
    """The bands the panel read for this chart, by run and group, in that order, each in step order."""
    if column not in dataframe.columns:
        return {}
    lines: dict[tuple[int, str], list[SeriesBand]] = {}
    for band in sorted(
        (band for cell in dataframe[column].dropna() for band in cell),
        key=lambda band: (band.run_id, band.group, band.step),
    ):
        lines.setdefault((band.run_id, band.group), []).append(band)
    return lines


def _run_names(dataframe: pd.DataFrame) -> dict[int, str]:
    if RUN_NAME_COLUMN not in dataframe.columns or MetricColumn.RUN_ID not in dataframe.columns:
        return {}
    named = dataframe.dropna(subset=[RUN_NAME_COLUMN]).drop_duplicates(subset=[MetricColumn.RUN_ID])
    return dict(zip(named[MetricColumn.RUN_ID], named[RUN_NAME_COLUMN], strict=True))


def _figure(
    lines: dict[tuple[int, str], list[SeriesBand]], names: dict[int, str], *, title: str, show_mean: bool
) -> tuple[list[dict[str, typing.Any]], SeriesBandHover]:
    """
    The traces of every line (its extremes, its quartiles, its median and its mean), and what the tooltip reads of them.

    A lone line is drawn whole. Among several, its extremes are left unfilled until it is hovered, and its quartiles
    are filled fainter, or not at all among more than `_QUARTILES_AT_REST_UP_TO`, so a dozen lines can be told apart.

    The colors are the theme's own (`series_color`), so a run is the color and dash (`series_dash`) it is in every
    other chart. With several groups it is the groups that get the colors, each its own wherever it is drawn
    (`group_slots`), and the runs are told apart by how their lines are dashed, which the legend keys in a neutral color.
    """
    runs = list(dict.fromkeys(run_id for run_id, _ in lines))
    groups = sorted({group for _, group in lines})
    by_group = len(groups) > 1
    slots = group_slots(groups)
    quartiles_at_rest = len(lines) <= _QUARTILES_AT_REST_UP_TO
    # How many times `_FILL_ALPHA` each band is filled at: among several lines, once its line is hovered
    # (`series_band_tooltip.js`, which fills them as these do); a few lines keep their quartiles meanwhile.
    extremes_fill, quartiles_fill = (1, 2) if len(lines) == 1 else (0, int(quartiles_at_rest))
    traces: list[dict[str, typing.Any]] = []
    drawn: list[_BandLine] = []
    for (run_id, group), rows in lines.items():
        run_label = names.get(run_id, f"Run {run_id}")
        color = series_color(slots[group] if by_group else run_id)
        dash = list(SeriesDash)[runs.index(run_id) % len(SeriesDash)] if by_group else series_dash(run_id)
        label = " · ".join(part for part in (run_label if len(runs) > 1 or not group else "", group) if part)
        legend = group if by_group else label
        steps = [band.step for band in rows]
        first = len(traces)
        traces += nested_band(
            steps,
            highs=[band.maximum for band in rows],
            near_highs=[band.p75 for band in rows],
            medians=[band.median for band in rows],
            near_lows=[band.p25 for band in rows],
            lows=[band.minimum for band in rows],
            outer_fill=_opaque_to(color, extremes_fill * _FILL_ALPHA),
            inner_fill=_opaque_to(color, quartiles_fill * _FILL_ALPHA),
            median_line={"width": 2, "color": color, "dash": dash.plotly},
            shared={"legendgroup": legend, "showlegend": False},
            # A group's entry in the legend is its first run's line; clicking it hides the group in every run.
            median_extra={"name": legend, "showlegend": run_id == runs[0] or not by_group},
        )
        if show_mean:
            traces.append(
                {
                    "type": "scatter",
                    "mode": "lines",
                    "x": steps,
                    "y": [band.mean for band in rows],
                    "line": {"width": 1.5, "dash": "dot", "color": color},
                    "legendgroup": legend,
                    "showlegend": False,
                }
            )
        drawn.append(
            _BandLine(
                label=label,
                color=color,
                dash=dash.dasharray,
                steps=steps,
                count=[band.count for band in rows],
                minimum=[band.minimum for band in rows],
                p25=[band.p25 for band in rows],
                median=[band.median for band in rows],
                p75=[band.p75 for band in rows],
                maximum=[band.maximum for band in rows],
                mean=[band.mean for band in rows] if show_mean else None,
                minimum_key=[band.minimum_key for band in rows],
                maximum_key=[band.maximum_key for band in rows],
                # `nested_band`'s traces: the extremes' edges, then the quartiles', each the second filling to the first.
                outer=first + 1,
                inner=first + 3,
                strokes=list(range(first + 4, len(traces))),
            )
        )
    if by_group and len(runs) > 1:
        traces += [
            {
                "type": "scatter",
                "mode": "lines",
                "x": [None],
                "y": [None],
                "name": names.get(run_id, f"Run {run_id}"),
                "line": {
                    "width": 2,
                    "color": _KEY_COLOR,
                    "dash": list(SeriesDash)[index % len(SeriesDash)].plotly,
                },
                "legendgroup": f"run {run_id}",
            }
            for index, run_id in enumerate(runs)
        ]
    hover = SeriesBandHover(
        title=title, fill_opacity=_FILL_ALPHA, quartiles_at_rest=quartiles_at_rest, lines=drawn
    )
    return traces, hover


def _layout(height: int, hover: SeriesBandHover) -> dict[str, typing.Any]:
    """
    The axes and legend as the Mantine charts beside it draw theirs (`line_chart.py`): dashed rows, dimmed ticks.

    Plotly's own hover is off: the tooltip and the cursor's line are `series_band_tooltip.js`'s, reading `hover`.
    """
    border = "var(--mantine-color-default-border)"
    ticks = {"size": 12, "color": "var(--mantine-color-dimmed)"}
    return plotly_layout(
        height,
        margin={"l": 10, "r": 20, "t": 10, "b": 10},
        font={"color": "var(--mantine-color-text)", "family": "var(--mantine-font-family)", "size": 12},
        xaxis={
            "title": {"text": "step", "font": ticks, "standoff": 8},
            "showgrid": False,
            "zeroline": False,
            "showline": True,
            "linecolor": border,
            "ticks": "outside",
            "tickcolor": border,
            "tickfont": ticks,
            "automargin": True,
        },
        yaxis={
            "gridcolor": border,
            "griddash": "dash",
            "zeroline": False,
            "tickfont": ticks,
            "tickformat": ".4~g",
            "automargin": True,
        },
        hovermode=False,
        legend={
            "orientation": "h",
            "x": 1,
            "xanchor": "right",
            "y": 1,
            "yanchor": "bottom",
            "maxheight": LEGEND_MAX_HEIGHT,
        },
        meta=hover.model_dump(mode="json"),
    )


def _note(lines: dict[tuple[int, str], list[SeriesBand]]) -> dmc.Text:
    """What the chart is of: how many metrics (the most a group logged at a step, summed), and how it draws them."""
    most: dict[str, int] = {}
    for (_, group), rows in lines.items():
        most[group] = max(most.get(group, 0), *(band.count for band in rows))
    groups = f" in {len(most)} groups" if len(most) > 1 else ""
    if len(lines) == 1:
        drawn = "a median line between the quartiles, inside the lowest and highest"
    elif len(lines) <= _QUARTILES_AT_REST_UP_TO:
        drawn = "each a median line between its quartiles: hover one for its lowest and highest"
    else:
        drawn = "each a median line: hover one for its quartiles, its lowest and its highest"
    return dmc.Text(f"{sum(most.values()):,} metrics{groups}, {drawn}", size="xs", c="dimmed")


def _instance(parameters: SeriesBandSettings, chart_id: str) -> str:
    """
    One id per chart and per settings, for the ids the browser-side colors are found by.

    The chart's own id is part of it, as for an image chart: the editor's preview renders a chart with the very
    settings it is about to be saved with, and a callback cannot resolve two components under one id.
    """
    return hashlib.shake_256(
        json.dumps([chart_id, parameters.model_dump()], sort_keys=True).encode()
    ).hexdigest(8)


class SeriesBandChart(ChartType[SeriesBandSettings, pd.DataFrame, dmc.Stack], frozen=True, extra="forbid"):
    """The spread of many metrics' values at each step: a median line between quartiles, inside the extremes."""

    name: typing.ClassVar[str] = "series_band"

    @typing.override
    @classmethod
    def parameter_type(cls) -> type[SeriesBandSettings]:
        return SeriesBandSettings

    @classmethod
    @typing.override
    def render(cls, parameters: SeriesBandSettings, dataframe: pd.DataFrame) -> dmc.Stack:
        return cls.render_in(parameters, dataframe, DEFAULT_RENDER_CONTEXT)

    @classmethod
    @typing.override
    def render_in(
        cls, parameters: SeriesBandSettings, dataframe: pd.DataFrame, context: RenderContext
    ) -> dmc.Stack:
        title = ", ".join(parameters.metrics)
        lines = _bands(dataframe, _request(parameters).column)
        if not lines:
            return nothing_logged(title)
        traces, hover = _figure(lines, _run_names(dataframe), title=title, show_mean=parameters.show_mean)
        layout = _layout(parameters.height, hover)
        graph = themed_graph(
            _KIND,
            _instance(parameters, context.chart_id),
            {"data": traces, "layout": layout},
            parameters.height,
        )
        return titled(title, html.Div(graph, className="dl-series-band"), _note(lines))

    @classmethod
    @typing.override
    def data_request(cls, parameters: SeriesBandSettings) -> DataRequest:
        # The spread is read in place of the metrics themselves, so the panel reads none of them for this chart.
        return DataRequest(series=frozenset({_request(parameters)} if parameters.metrics else ()))

    @classmethod
    @typing.override
    def natural_width(cls, parameters: SeriesBandSettings) -> int:
        return parameters.width or round(parameters.height * 16 / 9)

    @classmethod
    @typing.override
    def field_column_kinds(cls) -> dict[str, ColumnKind]:
        return {"metrics": ColumnKind.METRIC}


def plug(app: Dash) -> None:
    """Plugin: registers this chart type, the step that gives its figures the theme's colors, and its tooltip."""
    SeriesBandChart.register(allow_override=True)
    register_themed_graphs(app, _KIND)
    serve_chart_tooltip(app)
    serve_asset(app, AssetKind.SCRIPT, _SCRIPT.name, _SCRIPT.read_bytes())
    serve_asset(app, AssetKind.STYLESHEET, _STYLES.name, _STYLES.read_bytes())
