"""
A chart of how many metrics' values spread at each step of a run, in groups of them if they are told how to group.

Drawn as a median line between the quartiles, inside the band the extremes make. With several lines (groups, or runs)
the bands would bury each other, so a few lines are drawn between their quartiles alone and more as their medians, and
hovering one brings out its bands and fades the rest. The tooltip (`series_band_tooltip.js`) follows the cursor: each line's median at the step
under it, and for the line hovered how many metrics logged a value there and which were the lowest and the highest, so a
band over thousands of metrics still points at the ones to look at.
"""

from __future__ import annotations

import typing
import weakref
from pathlib import Path

import dash_mantine_components as dmc
import pandas as pd
from dash import html
from pydantic import BaseModel, Field

from dlboard import models
from dlboard._compat import StrEnum
from dlboard.plugins.charts._band_traces import nested_band
from dlboard.plugins.charts._chart_title import titled
from dlboard.plugins.charts._chart_tooltip import TOOLTIP_OFFSET, serve_chart_tooltip
from dlboard.plugins.charts._empty_chart import nothing_logged
from dlboard.plugins.charts._grouping import run_names
from dlboard.plugins.charts._legend import Legend
from dlboard.plugins.charts._run_groups import group_slots
from dlboard.plugins.charts._themed_figure import (
    chart_height,
    plotly_layout,
    register_themed_graphs,
    themed_graph,
)
from dlboard.serve import AssetKind, SeriesDash, series_color, series_dash, serve_asset

if typing.TYPE_CHECKING:
    from dash import Dash
    from dash.development.base_component import Component

type BandLines = dict[tuple[int, str], list[models.SeriesBand]]
"""The spreads each line of a chart is drawn from, in step order, by the line's run and group."""


class SpreadOf(StrEnum):
    """What the values a line spreads are, which says what it is drawn through."""

    METRICS = "metrics"
    """A value of each of many metrics: their median, which one far off does not move."""
    SAMPLES = "samples"
    """What one metric was measured at: their mean, which is the value logged, as every other chart draws it."""


_KIND: typing.Final = "series-band"
"""Its graphs' kind (`themed_graph`), and a sample spread's."""

_served: typing.Final[weakref.WeakSet[Dash]] = weakref.WeakSet()
"""The apps that have what the bands need (`serve_bands`)."""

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


class _BandLine(BaseModel, frozen=True, extra="forbid"):
    """
    One line of the chart, as its tooltip reads it: the spread at each of its steps, and which traces draw it.

    The statistics are columns, a value per step (`models.SeriesBand`'s). `color` is a theme variable the browser resolves
    (`plotly_colors.js`), and `dash` an SVG dash array, so the tooltip keys each line as the chart draws it.
    """

    label: str
    color: str
    dash: str
    steps: list[int]
    count: list[int]
    minimum: list[float]
    center: list[float]
    """What the line is drawn through: the median of metrics' values, or the mean of samples."""
    p25: list[float]
    p75: list[float]
    maximum: list[float]
    beside: list[float] | None
    """The other of the two, if the tooltip says it."""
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
    the others'; `outer_at_rest` and `inner_at_rest` are how opaque each line's extremes and quartiles are while none is.
    A band is shown and hidden by its fill color, not its trace's opacity, which Plotly does not apply to a fill.
    """

    title: str
    spread_of: SpreadOf
    offset: int = TOOLTIP_OFFSET
    """How far, in px, the tooltip is drawn from the cursor, as every chart's (`_chart_tooltip.py`)."""
    fill_opacity: float
    outer_at_rest: float
    inner_at_rest: float
    lines: list[_BandLine]


def _request(parameters: SeriesBandSettings) -> models.SeriesBandRequest:
    return models.SeriesBandRequest(
        patterns=frozenset(parameters.metrics),
        grid=parameters.grid,
        runs=parameters.runs,
        group_by=() if parameters.group_by is None else (parameters.group_by,),
        max_groups=parameters.max_groups,
    )


def bands_in(dataframe: pd.DataFrame, column: str) -> BandLines:
    """The bands the panel read for this chart, by run and group, in that order, each in step order."""
    if column not in dataframe.columns:
        return {}
    lines: BandLines = {}
    for band in sorted(
        (band for cell in dataframe[column].dropna() for band in cell),
        key=lambda band: (band.run_id, band.group, band.step),
    ):
        lines.setdefault((band.run_id, band.group), []).append(band)
    return lines


def _at_rest(lines: int, spread_of: SpreadOf) -> tuple[float, float]:
    """
    How opaque the extremes and the quartiles of each of `lines` lines are filled while none is hovered.

    A few lines of samples keep their extremes, fainter: a spike of a few seconds is in nothing else that is drawn.
    """
    if lines == 1:
        return _FILL_ALPHA, 2 * _FILL_ALPHA
    if lines > _QUARTILES_AT_REST_UP_TO:
        return 0.0, 0.0
    match spread_of:
        case SpreadOf.METRICS:
            return 0.0, _FILL_ALPHA
        case SpreadOf.SAMPLES:
            return _FILL_ALPHA * 2 / 3, _FILL_ALPHA


def _figure(
    lines: BandLines,
    names: dict[int, str],
    *,
    title: str,
    spread_of: SpreadOf,
    show_mean: bool,
) -> tuple[list[dict[str, typing.Any]], SeriesBandHover]:
    """
    The traces of every line (its extremes, its quartiles, its center and its mean), and what the tooltip reads of them.

    A lone line is drawn whole. Among several its bands are fainter until it is hovered (`_at_rest`), so a dozen lines
    can be told apart.

    The colors are the theme's own (`series_color`), so a run is the color and dash (`series_dash`) it is in every
    other chart. With several groups it is the groups that get the colors, each its own wherever it is drawn
    (`group_slots`), and the runs are told apart by how their lines are dashed, which the legend keys in a neutral color.
    """
    runs = list(dict.fromkeys(run_id for run_id, _ in lines))
    groups = sorted({group for _, group in lines})
    by_group = len(groups) > 1
    slots = group_slots(groups)
    outer_at_rest, inner_at_rest = _at_rest(len(lines), spread_of)
    traces: list[dict[str, typing.Any]] = []
    drawn: list[_BandLine] = []
    for (run_id, group), rows in lines.items():
        run_label = names.get(run_id, f"Run {run_id}")
        color = series_color(slots[group] if by_group else run_id)
        dash = list(SeriesDash)[runs.index(run_id) % len(SeriesDash)] if by_group else series_dash(run_id)
        label = " · ".join(part for part in (run_label if len(runs) > 1 or not group else "", group) if part)
        legend = group if by_group else label
        steps = [band.step for band in rows]
        means, medians = [band.mean for band in rows], [band.median for band in rows]
        match spread_of:
            case SpreadOf.SAMPLES:
                center, beside = means, medians
            case SpreadOf.METRICS:
                center, beside = medians, means if show_mean else None
        first = len(traces)
        traces += nested_band(
            steps,
            highs=[band.maximum for band in rows],
            near_highs=[band.p75 for band in rows],
            medians=center,
            near_lows=[band.p25 for band in rows],
            lows=[band.minimum for band in rows],
            outer_fill=_opaque_to(color, outer_at_rest),
            inner_fill=_opaque_to(color, inner_at_rest),
            median_line={"width": 2, "color": color, "dash": dash.plotly},
            shared={"legendgroup": legend, "showlegend": False},
            # A group's entry in the legend is its first run's line; clicking it hides the group in every run.
            # A line of one point is drawn as the dot it is.
            median_extra={
                "name": legend,
                "showlegend": run_id == runs[0] or not by_group,
                "mode": "lines" if len(rows) > 1 else "markers",
            },
        )
        if show_mean:
            traces.append(
                {
                    "type": "scatter",
                    "mode": "lines",
                    "x": steps,
                    "y": means,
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
                center=center,
                p75=[band.p75 for band in rows],
                maximum=[band.maximum for band in rows],
                beside=beside,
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
        title=title,
        spread_of=spread_of,
        fill_opacity=_FILL_ALPHA,
        outer_at_rest=outer_at_rest,
        inner_at_rest=inner_at_rest,
        lines=drawn,
    )
    return traces, hover


def _layout(hover: SeriesBandHover, *, legend: bool) -> dict[str, typing.Any]:
    """
    The theme's axes and legend (`_themed_figure`), the legend drawn if `legend`, with Plotly's own hover off.

    The tooltip and the cursor's line are `series_band_tooltip.js`'s, reading `hover`.
    """
    return plotly_layout(
        xaxis={"title": {"text": "step"}},
        yaxis={"tickformat": ".4~g"},
        hovermode=False,
        showlegend=legend,
        meta=hover.model_dump(mode="json"),
    )


def draw_bands(  # noqa: PLR0913 -- what is drawn, then how
    lines: BandLines,
    names: dict[int, str],
    *,
    title: str,
    identity: tuple[str, BaseModel],
    height: int,
    legend: bool,
    spread_of: SpreadOf,
    notes: typing.Sequence[Component],
    show_mean: bool = False,
) -> dmc.Stack:
    """The chart of `lines`, `identity` being its id and settings (`themed_graph`), with its `notes` under it."""
    traces, hover = _figure(lines, names, title=title, spread_of=spread_of, show_mean=show_mean)
    layout = _layout(hover, legend=legend)
    graph = themed_graph(_KIND, identity, {"data": traces, "layout": layout}, chart_height(height))
    return titled(title, html.Div(graph, className="dl-series-band"), *notes)


def how_drawn(lines: int, spread_of: SpreadOf) -> str:
    """How a chart of `lines` lines, of the spreads of `spread_of`, draws them, for the note under it."""
    center = "mean" if spread_of is SpreadOf.SAMPLES else "median"
    if lines == 1 or (lines <= _QUARTILES_AT_REST_UP_TO and spread_of is SpreadOf.SAMPLES):
        return f"a {center} line between the quartiles, inside the lowest and highest"
    if lines <= _QUARTILES_AT_REST_UP_TO:
        return f"each a {center} line between its quartiles: hover one for its lowest and highest"
    return f"each a {center} line: hover one for its quartiles, its lowest and its highest"


def serve_bands(app: Dash) -> None:
    """What the bands need of the page, once for `app`: the theme's colors for their graphs, and their tooltip."""
    if app in _served:
        return
    _served.add(app)
    register_themed_graphs(app, _KIND)
    serve_chart_tooltip(app)
    serve_asset(app, AssetKind.SCRIPT, _SCRIPT.name, _SCRIPT.read_bytes())
    serve_asset(app, AssetKind.STYLESHEET, _STYLES.name, _STYLES.read_bytes())


def _note(lines: BandLines) -> dmc.Text:
    """What the chart is of: how many metrics (the most a group logged at a step, summed), and how it draws them."""
    most: dict[str, int] = {}
    for (_, group), rows in lines.items():
        most[group] = max(most.get(group, 0), *(band.count for band in rows))
    groups = f" in {len(most)} groups" if len(most) > 1 else ""
    drawn = how_drawn(len(lines), SpreadOf.METRICS)
    return dmc.Text(f"{sum(most.values()):,} metrics{groups}, {drawn}", size="xs", c="dimmed")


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
        # The colors are the groups' when there are several (`_figure`), which the run table does not key.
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
