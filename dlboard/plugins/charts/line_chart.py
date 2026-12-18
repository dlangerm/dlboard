"""A line chart."""

from __future__ import annotations

import contextlib
import dataclasses
import typing
from pathlib import Path

import dash_mantine_components as dmc
import numpy as np
import pandas as pd
from dash import html
from pydantic import BaseModel, Field, model_validator

from dlboard.models import (
    ADVANCED_SECTION,
    DISPLAY_SECTION,
    LAYERED,
    MIN_SAMPLE_SIZE,
    RUN_NAME_COLUMN,
    ChartType,
    ColumnKind,
    DataRequest,
    KeyPatterns,
    MetricColumn,
    MetricReduction,
    MetricReductions,
    NamePatternList,
    RenderContext,
    Slider,
)
from dlboard.plugins.charts._axis_label import (
    DEFAULT_MAX_AXIS_LABEL_CHARS,
    MaxAxisLabelChars,
    fit_axis_label,
)
from dlboard.plugins.charts._chart_title import titled
from dlboard.plugins.charts._chart_tooltip import TOOLTIP_PROPS, serve_chart_tooltip
from dlboard.plugins.charts._empty_chart import nothing_logged, nothing_to_place
from dlboard.plugins.charts._grouping import column_as_metrics, metric_columns, metric_labels, names_several
from dlboard.plugins.charts._legend import Legend, runs_legend
from dlboard.plugins.charts._run_groups import grouped_traces, groups_of
from dlboard.plugins.charts._sampling import DEFAULT_MAX_POINTS, MIN_MAX_POINTS, shared_sample_grid
from dlboard.plugins.charts._themed_figure import (
    chart_height,
    plotly_layout,
    register_themed_graphs,
    themed_graph,
)
from dlboard.serve import AssetKind, SeriesDash, series_color, series_dash, serve_asset

if typing.TYPE_CHECKING:
    from dash import Dash

_BOOKKEEPING_COLS = frozenset({MetricColumn.RUN_ID, MetricColumn.TIMESTAMP_UTC})


READ_NOTE_FACTOR: typing.Final = 4
"""A chart that read more than this many times the points it can draw (`max_points`) says how many it read."""
DEFAULT_MAX_METRICS: typing.Final = 12
"""The most metrics a line chart draws unless told otherwise: each is a color of its own, and past a dozen they are too many to tell apart."""


def not_against_itself(column: str, x_axis: str) -> None:
    """
    Refuse an x axis that is the chart's own column: drawn against itself it shows nothing, and its frame has it twice.

    So a panel's or a page's chart settings that set it (an x axis of `epoch`) leave the chart of `epoch` on its own.
    """
    if x_axis == column:
        msg = f"{column} can't be drawn against itself: pick another x axis"
        raise ValueError(msg)


def _read_note(read: int, drawn: int) -> dmc.Text:
    """What a chart that read far more than it draws says under itself: it is slow for what it shows."""
    return dmc.Text(
        f"{read:,} points read, {drawn:,} drawn: logging less often (Lightning's log_every_n_steps) draws this faster",
        size="xs",
        c="dimmed",
    )


def _metric_key(labels: list[str]) -> dmc.Group:
    """Which color is which metric, in a chart of several: the run table keys the runs, whose lines are dashed as they are."""
    return dmc.Group(
        [
            dmc.Group(
                [
                    html.Span(
                        style={
                            "width": 10,
                            "height": 10,
                            "borderRadius": "50%",
                            "background": series_color(index),
                        }
                    ),
                    dmc.Text(label, size="xs"),
                ],
                gap=4,
            )
            for index, label in enumerate(labels)
        ],
        gap="sm",
    )


_TOOLTIP_JS_PATH = Path(__file__).with_name("line_chart_tooltip.js")

_TOOLTIP_CONTENT: typing.Final = "lineChartTooltip"
"""Draws the hover tooltip itself (`line_chart_tooltip.js`), in place of Mantine's default."""

# Recharts' XAxis has no real time/date scale (only "number"/"category") -- a "date" x-axis is
# rendered as a numeric one, epoch-milliseconds-valued, with a tick/tooltip formatter
# (`line_chart_tooltip.js`) turning that back into a calendar date client-side.
_TOOLTIP_LABEL_FORMATTER: typing.Final = {
    "date": "lineChartTooltipLabelDate",
    "time": "lineChartTooltipLabelTime",
}
_TICK_FORMATTER: typing.Final = {
    "date": "lineChartDateTick",
    "time": "lineChartTimeTick",
}


YScale = typing.Literal["linear", "log"]
"""How a line chart spaces its values: evenly, or by order of magnitude."""

_GROUPED_KIND: typing.Final = "grouped-line"
"""The kind of a grouped line chart's graph (`themed_graph`)."""

_RAW: typing.Final = "__raw"
"""The suffix of a smoothed run's logged values: its frame column, and its tooltip one (`"<run_id>__raw__y"`)."""
_VALUE: typing.Final = "__value__"
"""A line's values, in the frame its lines are drawn from, whichever metric they are of."""
_LINE: typing.Final = "__line__"
"""Which line (`_Line.key`) a point of that frame is on."""


def _smoothed(df: pd.DataFrame, x_axis: str, column: str, weight: float) -> pd.DataFrame:
    """
    `df` with each line's `column` smoothed in x order, and what it logged kept beside it (`column + _RAW`).

    TensorBoard's debiased exponential moving average, which is pandas' `ewm(adjust=True)`: each point a weighted mean of
    the run's points up to it, the latest weighted most. Smoothed here, over every point read, before the line is
    thinned to `max_points`: smoothing the thinned points would draw a different curve at every `max_points`.
    """
    if not weight:
        return df

    def average(values: pd.Series) -> pd.Series:
        return values.ewm(alpha=1 - weight, adjust=True).mean()

    ordered = df.sort_values([_LINE, x_axis])
    return ordered.assign(
        **{f"{column}{_RAW}": ordered[column], column: ordered.groupby(_LINE)[column].transform(average)}
    )


def _placeable(df: pd.DataFrame, column: str, y_scale: YScale) -> tuple[pd.DataFrame, list[dmc.Text]]:
    """The points of `df` a `y_scale` axis can place, and a note of how many it can't: a log axis has no 0 or below."""
    match y_scale:
        case "linear":
            return df, []
        case "log":
            placeable = df[column] > 0
            unplaceable = (~placeable).sum()
            note = f"{unplaceable:,} values at or below 0 left out: a log scale can't place them"
            return df[placeable], [dmc.Text(note, size="xs", c="dimmed")] if unplaceable else []


_VALUE_AXIS: typing.Final = {
    "width": 1,
    "mirror": True,
    "tickLine": False,
    "tick": {
        "fontSize": 12,
        "fill": "currentColor",
        "style": {
            "paintOrder": "stroke",
            "stroke": "var(--mantine-color-body)",
            "strokeWidth": 3,
            "strokeLinejoin": "round",
        },
    },
}
"""
The value (y) axis, drawn inside the plot: each tick label just right of its left edge, centred on its gridline, which
a halo of the page's background clears from behind the label.
The axis takes 1 px (Recharts draws nothing for one of 0), so the plot starts at the chart's left edge however long its
labels are: Recharts 2 can't size an axis to its labels, and a fixed width left a gap beside a short one.
"""


def _y_axis_props(y_scale: YScale) -> dict[str, typing.Any]:
    """The value axis: drawn inside the plot, with its tick format, and for a log scale the data's own range."""
    props = _VALUE_AXIS | {"tickFormatter": {"function": "lineChartValueTick"}}
    match y_scale:
        case "linear":
            return props
        case "log":
            return props | {"scale": "log", "domain": ["auto", "auto"], "allowDataOverflow": True}


def _nearest_fill_pivot(df: pd.DataFrame, x_axis: str, column: str) -> pd.DataFrame:
    """
    Pivot `df` (long: `[x_axis, _LINE, column]`) into one row per x that *any* line has a point at.

    Each line (a run's, or with several metrics a run's of one of them) gets three columns, named by it as a run's are:

    - `"<run_id>"`, the plotted one: only what the run really logged at that x, empty elsewhere.
      The line is drawn straight between a run's logged points (Mantine's `connectNulls`), not
      through values it never logged.
    - `"<run_id>__y"`, the run's *nearest* logged value (`merge_asof(..., direction="nearest")`),
      for the tooltip. Runs routinely log at different x's (different step counts, different
      sampling), so going by the plotted column alone, runs would pop in and out of the tooltip
      depending on exactly which x is hovered.
    - `"<run_id>__x"`, the x that nearest value came from, so the tooltip can say where it really
      came from, rather than implying it was logged at the hovered x.

    Filling stops at a run's own first and last logged x: outside that range the run's cells stay
    empty. Otherwise a run that stopped early would show its final value out to the longest run's
    last step, as if it had kept logging it.

    The runs are placed with numpy, once the rows are sorted by run and x, not with a `merge_asof` per run: a chart of
    a few dozen runs paid more for pandas' calls than for the data, a third of drawing a page of line charts (#744).
    """
    raw = f"{column}{_RAW}"
    values = [column, *([raw] if raw in df.columns else [])]
    ordered = df.sort_values([_LINE, x_axis], kind="stable")
    all_x = ordered[x_axis].drop_duplicates().sort_values().reset_index(drop=True)
    every, logged = _axis_positions(all_x), _axis_positions(ordered[x_axis])
    logged_x = ordered[x_axis].to_numpy()
    logged_values = {value: ordered[value].to_numpy(dtype=float) for value in values}
    keys, starts = np.unique(ordered[_LINE].to_numpy(), return_index=True)
    result: dict[str, typing.Any] = {x_axis: all_x}
    for key, rows in zip(keys, np.split(np.arange(len(ordered)), starts[1:]), strict=True):
        xs = logged[rows]
        nearest = rows[_nearest(xs, every)]
        in_range: np.ndarray = (every >= xs[0]) & (every <= xs[-1])
        logged_here: np.ndarray = logged[nearest] == every
        result[str(key)] = np.where(logged_here, logged_values[column][nearest], np.nan)
        result[f"{key}__y"] = np.where(in_range, logged_values[column][nearest], np.nan)
        result[f"{key}__x"] = pd.Series(logged_x[nearest]).where(in_range)
        if raw in values:  # a smoothed line's logged value, named in the tooltip beside its smoothed one
            result[f"{key}{_RAW}__y"] = np.where(in_range, logged_values[raw][nearest], np.nan)
    return pd.DataFrame(result)


def _axis_positions(x: pd.Series) -> np.ndarray:
    """Where each x sits on the axis, as numbers to measure distances with: a time as its integer ticks."""
    return x.to_numpy(dtype="int64" if pd.api.types.is_datetime64_any_dtype(x) else float)


def _nearest(xs: np.ndarray, every: np.ndarray) -> np.ndarray:
    """For each of `every`, the index of the nearest of `xs` (sorted): the earlier of two as near, as `merge_asof`'s."""
    before = np.searchsorted(xs, every, side="right") - 1
    after = np.searchsorted(xs, every, side="left")
    earlier, later = np.clip(before, 0, len(xs) - 1), np.clip(after, 0, len(xs) - 1)
    later_is_nearer: np.ndarray = (after < len(xs)) & (
        (before < 0) | (xs[later] - every < every - xs[earlier])
    )
    return np.where(later_is_nearer, later, earlier)


def _to_epoch_millis(column: pd.Series) -> pd.Series:
    """
    Coerce `column` to a numeric epoch-milliseconds series, keeping unparseable values as NaN.

    Dividing the raw `int64` view by a fixed power of ten (the obvious approach) silently gives
    the wrong unit -- `pd.to_datetime` doesn't consistently pick nanosecond resolution (pandas 2.x
    parses ISO8601 strings as `datetime64[us]` here), so a fixed `// 10**6` divisor is only correct
    some of the time. Subtracting the epoch as a `Timestamp` and dividing by a `Timedelta` is
    resolution-agnostic, and NaT survives it as NaN for free.
    """
    as_datetime = (
        column
        if pd.api.types.is_datetime64_any_dtype(column)
        else pd.to_datetime(column, utc=True, errors="coerce", format="ISO8601")
    )
    if as_datetime.dt.tz is None:
        as_datetime = as_datetime.dt.tz_localize("UTC")
    return (as_datetime - pd.Timestamp("1970-01-01", tz="UTC")) / pd.Timedelta(milliseconds=1)


class LineChartSettings(BaseModel, frozen=True, extra="forbid", use_attribute_docstrings=True):
    """Line chart settings."""

    metrics: NamePatternList = Field(min_length=1)
    """The metrics to draw, a line for each run of each: names, and patterns (`train/loss_*`) for many at once."""
    x_axis: typing.Annotated[str, LAYERED]
    height: typing.Annotated[int, DISPLAY_SECTION] = 300
    width: typing.Annotated[int | None, DISPLAY_SECTION] = Field(default=None)
    """Overall chart width in px. Leave blank to size it automatically from height."""
    sample: typing.Annotated[bool, ADVANCED_SECTION] = Field(default=True)
    """Downsample each run's series, keeping its peaks and valleys, so huge series stay smooth to render."""
    max_points: typing.Annotated[int, ADVANCED_SECTION] = Field(default=DEFAULT_MAX_POINTS, ge=MIN_MAX_POINTS)
    """Target point count per run when sample is enabled. A series of more than `DLBOARD_SAMPLE_METRICS_OVER` (40,000) values is read as a sample of at most its read sample size, so no more of it is drawn."""
    read_sample_size: typing.Annotated[int | None, ADVANCED_SECTION] = Field(default=None, ge=MIN_SAMPLE_SIZE)
    """How many values of a series of more than `DLBOARD_SAMPLE_METRICS_OVER` (40,000) to read, at most (and at least half as many), evenly over its steps; blank for the server's `DLBOARD_METRIC_SAMPLE_SIZE` (4,096). More catches more of the spikes between sampled steps, and reads longer: a sample at least as large as a series reads it whole. A panel's or the page's chart settings can set it for every line chart in them, and a panel reads each series once, at the largest size its charts ask for."""
    max_axis_label_chars: typing.Annotated[
        MaxAxisLabelChars, DISPLAY_SECTION, Field(title="Max axis label characters")
    ] = DEFAULT_MAX_AXIS_LABEL_CHARS
    """Longest axis title, in characters. A longer metric name is shortened to its last characters behind an ellipsis, so it stays inside the chart; raise it for a taller or wider chart."""
    x_axis_type: typing.Annotated[typing.Literal["number", "category", "date", "time"], DISPLAY_SECTION] = (
        Field(default="number")
    )
    """"number" spaces points by their actual value (step 10 sits 10x as far from 0 as step 1); "category" gives every distinct x value equal spacing regardless of its size; "date" treats the axis as a timestamp (e.g. timestamp_utc), showing real calendar dates; "time" treats it as an elapsed duration in seconds, showing it as h:mm:ss."""
    smoothing: typing.Annotated[float, DISPLAY_SECTION, Slider(step=0.01)] = Field(
        default=0.0, ge=0.0, le=0.99
    )
    """Smooths each run's line as TensorBoard does (a debiased moving average): 0 is off, 0.9 smooths a lot. The tooltip names each logged value beside its smoothed one."""
    y_scale: typing.Annotated[YScale, DISPLAY_SECTION] = Field(default="linear")
    """"log" for values spread over orders of magnitude (a loss early and late in training). It can't place a value at or below 0: those are left out, and the chart says how many."""
    group_by: typing.Annotated[str, DISPLAY_SECTION] = Field(default="")
    """A hyperparameter (`lr`): a line per value of it, the mean of its runs in a band from the lowest to the highest. Leave blank for a line per run."""
    legend: typing.Annotated[Legend, DISPLAY_SECTION] = Legend.AUTO
    """"auto" names the groups with Group by, and draws no legend of a line per run: the run table keys each run by its color, and the tooltip names it."""
    max_groups: typing.Annotated[int, ADVANCED_SECTION] = Field(
        default=12, ge=1, le=24, title="Max groups (Group by)"
    )
    """The most groups drawn, in the order of their values: past a dozen the bands are too many to tell apart."""
    max_metrics: typing.Annotated[int, ADVANCED_SECTION] = Field(default=DEFAULT_MAX_METRICS, ge=1, le=24)
    """The most metrics drawn, in the order they are named: each is a color of its own, and past a dozen they are too many to tell apart."""

    @model_validator(mode="before")
    @classmethod
    def _column_is_one_metric(cls, data: object) -> object:  # dlboard-ignore[forbid-string-ignore]
        return column_as_metrics(data)

    @model_validator(mode="after")
    def _distinct_axes(self) -> typing.Self:
        for metric in self.metrics:
            not_against_itself(metric, self.x_axis)
        if self.group_by and names_several(self.metrics):
            msg = "Group by draws the bands of one metric: name one, or leave Group by blank"
            raise ValueError(msg)
        return self

    @property
    def title(self) -> str:
        """What it draws, as its title says it."""
        return ", ".join(self.metrics)


@dataclasses.dataclass(frozen=True, order=True)
class _Line:
    """A line of a chart: a run's points of one of its metrics, drawn in the order of the metrics, then the runs."""

    metric: int
    """Where its metric is in `_Lines.metrics`."""
    run_id: int
    key: str
    """What it is called in the pivot and to the tooltip: its run's id, or with several metrics the run's and metric's."""


@dataclasses.dataclass(frozen=True)
class _Lines:
    """The lines a chart draws, however it draws them: each run's points, nearest-filled (`_nearest_fill_pivot`)."""

    pivot: pd.DataFrame
    lines: list[_Line]
    metrics: list[str]
    """The metrics drawn: a color each, when there are several."""
    notes: list[dmc.Text]
    single_point: bool
    """Whether a run has a single point, drawn as a dot: there is no line to draw of it."""


def _points(
    dataframe: pd.DataFrame, x_col: str, x_values: pd.Series, metrics: list[str]
) -> tuple[pd.DataFrame, dict[str, _Line]]:
    """
    Each line's points, its run's mean at each x, as `_VALUE` on the line `_LINE`; and the lines, by `_Line.key`.

    A chart of one metric keys its lines by their runs alone, as it always did.
    """
    per_metric: list[pd.DataFrame] = []
    lines: dict[str, _Line] = {}
    for index, metric in enumerate(metrics):
        logged = dataframe[["run_id", metric]].assign(**{x_col: x_values}).dropna(subset=[x_col, metric])
        means = logged.groupby([x_col, "run_id"], as_index=False)[[metric]].mean()
        suffix = f"_m{index}" if len(metrics) > 1 else ""
        per_metric.append(
            means.rename(columns={metric: _VALUE}).assign(
                **{_LINE: means["run_id"].astype(str) + suffix if suffix else means["run_id"]}
            )
        )
        lines |= {
            f"{run_id}{suffix}": _Line(index, int(run_id), f"{run_id}{suffix}")
            for run_id in means["run_id"].unique()
        }
    return pd.concat(per_metric, ignore_index=True) if len(per_metric) > 1 else per_metric[0], lines


def _lines(parameters: LineChartSettings, dataframe: pd.DataFrame) -> _Lines | dmc.Stack:
    """The runs' points as the axes place them, smoothed and thinned; or what the chart says instead, if there are none."""
    x_col = parameters.x_axis
    named = [metric for metric in metric_columns(dataframe, parameters.metrics) if metric != x_col]
    if not named:
        return nothing_logged(parameters.title)
    metrics = named[: parameters.max_metrics]
    x_values = dataframe[x_col]
    if str(x_values.dtype) in ("object", "str"):
        with contextlib.suppress(ValueError, TypeError):
            x_values = pd.to_datetime(x_values, utc=True, format="ISO8601")
    if parameters.x_axis_type == "date":
        x_values = _to_epoch_millis(x_values)
    has_x = x_values.notna()
    if (
        not has_x.any()
    ):  # rows, but no x the axis can place (no date, for a date axis): say so, not a blank chart
        return nothing_to_place(parameters.title, x_col)

    read = int(dataframe.loc[has_x, metrics].notna().to_numpy().sum())
    df, known = _points(dataframe, x_col, x_values, metrics)
    df, notes = _placeable(df, _VALUE, parameters.y_scale)
    if len(named) > len(metrics):
        notes.append(
            dmc.Text(
                f"{len(named) - len(metrics)} more metrics not drawn: raise max_metrics",
                size="xs",
                c="dimmed",
            )
        )
    df = _smoothed(df, x_col, _VALUE, parameters.smoothing)
    if parameters.sample:
        # Sample against every sibling metric column sharing this x-axis, not just this
        # chart's own -- so every chart in the panel picks the same x-values and stays
        # aligned when synced, regardless of which metric each one plots.
        value_cols = sorted(
            {
                str(c)
                for c, dtype in dataframe.dtypes.items()
                if c not in _BOOKKEEPING_COLS and c != x_col and pd.api.types.is_numeric_dtype(dtype)
            }
            | set(metrics)
        )
        wide = dataframe.loc[has_x, ["run_id", *value_cols]].assign(**{x_col: x_values[has_x]})
        if wide.duplicated(["run_id", x_col]).any():
            wide = wide.groupby(["run_id", x_col], as_index=False).mean()
        grid = shared_sample_grid(
            wide, x_col=x_col, group_col="run_id", value_cols=value_cols, max_points=parameters.max_points
        )
        df = df.merge(grid, on=["run_id", parameters.x_axis], how="inner")
    if df.empty:  # every value was one a log scale can't place
        return titled(parameters.title, nothing_to_place(parameters.title, x_col), *notes)
    if read > READ_NOTE_FACTOR * parameters.max_points:
        notes.append(_read_note(read, len(df)))
    return _Lines(
        pivot=_nearest_fill_pivot(df, x_axis=parameters.x_axis, column=_VALUE),
        lines=sorted(known[str(line)] for line in df[_LINE].unique()),
        metrics=metrics,
        notes=notes,
        # A run with one point (an x-axis its values share, like a learning rate that never changes) has no line to
        # draw, so it is drawn as the dot it is.
        single_point=bool((df.groupby(_LINE).size() == 1).any()),
    )


def _grouped(parameters: LineChartSettings, dataframe: pd.DataFrame, chart_id: str) -> dmc.Stack:
    """The runs grouped by `group_by`'s value: a band and a mean line per group (`_run_groups`), with Plotly."""
    lines = _lines(parameters, dataframe)
    if not isinstance(lines, _Lines):
        return lines
    groups = groups_of(dataframe, parameters.group_by)
    traces, left_out = grouped_traces(
        lines.pivot, parameters.x_axis, groups, parameters.group_by, parameters.max_groups
    )
    layout = plotly_layout(
        xaxis={
            "title": {"text": parameters.x_axis},
            "type": {"date": "date", "category": "category"}.get(parameters.x_axis_type, "linear"),
        },
        yaxis={"type": parameters.y_scale},
        hovermode="x unified",
        showlegend=parameters.legend.drawn(needed=True),
    )
    notes = [
        dmc.Text(
            f"{len(set(groups.values()))} groups of {len(groups)} runs: a group's mean, in a band from its lowest run to its highest",
            size="xs",
            c="dimmed",
        ),
        *(
            [dmc.Text(f"{left_out} more groups not drawn: raise max_groups", size="xs", c="dimmed")]
            if left_out
            else []
        ),
        *lines.notes,
    ]
    graph = themed_graph(
        _GROUPED_KIND,
        (chart_id, parameters),
        {"data": traces, "layout": layout},
        chart_height(parameters.height),
    )
    return titled(parameters.title, graph, *notes)


class LineChart(ChartType[LineChartSettings, pd.DataFrame, dmc.Stack], frozen=True, extra="forbid"):
    """a line chart."""

    name: typing.ClassVar[str] = "line"

    @typing.override
    @classmethod
    def parameter_type(cls) -> type[LineChartSettings]:
        return LineChartSettings

    @classmethod
    @typing.override
    def render_in(
        cls, parameters: LineChartSettings, dataframe: pd.DataFrame, context: RenderContext
    ) -> dmc.Stack:
        """A line per run, or with `group_by` a band and a mean line per group of runs (`_run_groups`)."""
        if dataframe.empty or not parameters.group_by:
            return cls.render(parameters, dataframe)
        return _grouped(parameters, dataframe, context.chart_id)

    @classmethod
    @typing.override
    def render(cls, parameters: LineChartSettings, dataframe: pd.DataFrame) -> dmc.Stack:
        if dataframe.empty:
            return nothing_logged(parameters.title)
        # `dataframe` is the caller's (a chart's own frame, but a test or a plugin may share one), so this works
        # on the few columns it needs and never writes to it.
        # Captured before the columns below are sliced down to just the plotted ones, and before
        # `_nearest_fill_pivot` rebuilds the frame from scratch -- `run_name` doesn't survive
        # either. A run with no name in the merged dataframe (an older, pre-auto-naming
        # row -- see `RUN_NAME_COLUMN`) falls back to its bare id, same as everywhere else that
        # reads `run.name`.
        run_names: dict[typing.Any, typing.Any] = (
            dataframe.drop_duplicates("run_id").set_index("run_id")[RUN_NAME_COLUMN].to_dict()
            if RUN_NAME_COLUMN in dataframe.columns
            else {}
        )
        lines = _lines(parameters, dataframe)
        if not isinstance(lines, _Lines):
            return lines
        notes, has_single_point_run = lines.notes, lines.single_point
        data = lines.pivot.to_dict(orient="records")
        # Several metrics are a color each, and a run's lines are told apart from the others' by their dash, as a series
        # band's runs are when its colors are the groups: by the run's place among the chart's, since the first runs by id
        # are all solid (`series_dash`). One metric's lines are each run's color and dash, as in every chart.
        several = len(lines.metrics) > 1
        runs = sorted({line.run_id for line in lines.lines})
        labels = metric_labels(parameters.metrics, lines.metrics)
        series = [
            {
                "name": line.key,
                "label": " · ".join(
                    [
                        run_names.get(line.run_id, f"Run {line.run_id}"),
                        *([labels[line.metric]] if several else []),
                    ]
                ),
                "color": series_color(line.metric if several else line.run_id),
                "strokeDasharray": (
                    list(SeriesDash)[runs.index(line.run_id) % len(SeriesDash)]
                    if several
                    else series_dash(line.run_id)
                ).dasharray,
            }
            for line in lines.lines
        ]
        if several and parameters.legend.drawn(needed=True):
            notes = [_metric_key(labels), *notes]

        x_axis_props: dict[str, typing.Any] = {
            "type": "category" if parameters.x_axis_type == "category" else "number"
        }
        if parameters.x_axis_type in _TICK_FORMATTER:
            x_axis_props["tickFormatter"] = {"function": _TICK_FORMATTER[parameters.x_axis_type]}
            # Recharts' default numeric-axis domain is `[0, "auto"]`, not the data's own range --
            # for an epoch-ms "date" axis that drags the left edge all the way back to 1970,
            # squeezing every real point into a sliver at the far right. "date"/"time" values are
            # never sensibly compared against 0 the way a "number" axis's data might be, so anchor
            # to the actual data range instead.
            x_axis_props["domain"] = ["dataMin", "dataMax"]
        label_formatter = _TOOLTIP_LABEL_FORMATTER.get(parameters.x_axis_type, "lineChartTooltipLabel")

        plot = dmc.LineChart(
            h=chart_height(parameters.height),
            data=data,  # pyrefly: ignore [bad-argument-type]
            dataKey=parameters.x_axis,
            series=series,  # pyrefly: ignore [bad-argument-type]
            xAxisLabel=fit_axis_label(parameters.x_axis, parameters.max_axis_label_chars),
            xAxisProps=x_axis_props,
            yAxisProps=_y_axis_props(parameters.y_scale),
            **runs_legend(parameters.legend),
            withXAxis=True,
            withYAxis=True,
            withDots=has_single_point_run,
            tickLine="xy",
            # Recharts animates a `<Line>`'s enter transition by default -- redrawing the whole
            # curve from scratch -- on *every* data-prop change, not just the first render. That
            # reads as the whole chart flashing/re-rendering each time a live-update poll delivers
            # new points, not just the line growing by one point. `lineProps` passes straight
            # through to Recharts' `Line` component, which is where this is actually controlled.
            lineProps={"isAnimationActive": False},
            # Placed as every chart places its tooltip (`TOOLTIP_PROPS`, `_chart_tooltip.py`).
            # `content` draws the tooltip (see `line_chart_tooltip.js`), formatting x-values -- the
            # hovered one, and any a series' nearest-filled value really came from -- with
            # labelFormatter. Recharts hands every tooltip prop on to `content`, which is how it
            # gets the axis name and the series: it lists every run with a value near the hovered
            # x (see `_nearest_fill_pivot`), not only those Recharts' own payload has a point for.
            tooltipProps={
                **TOOLTIP_PROPS,
                "content": {"function": _TOOLTIP_CONTENT},
                "labelFormatter": {"function": label_formatter},
                "xAxisName": parameters.x_axis,
                "chartTitle": parameters.title,
                "series": series,
            },
            # syncMethod="value" matches synced charts by x-axis value rather than
            # array index — needed because sampled/unsampled charts (or charts
            # sampled at different rates) don't share row counts, so index-based
            # sync (Recharts' default) lines up the wrong points across charts.
            #
            # The margin leaves room for half a tick label at the top and the right, where the highest value and the
            # last x tick are drawn centred on the plot's edge; none on the left, where the value axis is inside.
            lineChartProps={
                "syncId": parameters.x_axis,
                "syncMethod": "value",
                "margin": {"left": 0, "right": 20, "top": 7, "bottom": 10},
            },
        )
        return titled(parameters.title, plot, *notes)

    @classmethod
    @typing.override
    def data_request(cls, parameters: LineChartSettings) -> DataRequest:
        hparams = frozenset({parameters.group_by} if parameters.group_by else ())
        # A thinned line over the steps (or their times) draws no more of a long series than a sample of it holds. Against
        # another metric it reads every step: a sample of each would pair their values only where their steps met.
        sampled = parameters.sample and parameters.x_axis in (MetricColumn.STEP, MetricColumn.TIMESTAMP_UTC)
        metrics = KeyPatterns(tuple(parameters.metrics))
        return DataRequest(
            metrics=metrics.exact | {parameters.x_axis},
            metric_patterns=metrics.wildcards,
            hparams=hparams,
            reductions=(
                MetricReductions(default=MetricReduction.SAMPLED, sample_size=parameters.read_sample_size)
                if sampled
                else MetricReductions()
            ),
        )

    @classmethod
    @typing.override
    def natural_width(cls, parameters: LineChartSettings) -> int:
        return parameters.width or round(parameters.height * 16 / 9)

    @classmethod
    @typing.override
    def field_column_kinds(cls) -> dict[str, ColumnKind]:
        return {"metrics": ColumnKind.METRIC, "x_axis": ColumnKind.METRIC, "group_by": ColumnKind.HPARAM}


def plug(app: Dash) -> None:
    """
    Plugin.

    Registers this chart type, plus the script its tooltip needs (see `render` and
    `line_chart_tooltip.js`), served from this app instance only via `serve_asset`.
    """
    LineChart.register(allow_override=True)
    register_themed_graphs(app, _GROUPED_KIND)
    serve_asset(app, AssetKind.SCRIPT, _TOOLTIP_JS_PATH.name, _TOOLTIP_JS_PATH.read_bytes())
    serve_chart_tooltip(app)
