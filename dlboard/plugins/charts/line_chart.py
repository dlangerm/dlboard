"""A line chart."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import typing
from pathlib import Path

import dash_mantine_components as dmc
import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, model_validator

from dlboard.models import (
    ADVANCED_SECTION,
    DEFAULT_RENDER_CONTEXT,
    DISPLAY_SECTION,
    LAYERED,
    RUN_NAME_COLUMN,
    ChartType,
    ColumnKind,
    DataRequest,
    MetricColumn,
    RenderContext,
    Slider,
)
from dlboard.plugins.charts._axis_label import DEFAULT_MAX_AXIS_LABEL_CHARS, MaxAxisLabelChars, fit_axis_label
from dlboard.plugins.charts._chart_title import titled
from dlboard.plugins.charts._empty_chart import nothing_logged, nothing_to_place
from dlboard.plugins.charts._run_groups import grouped_traces, groups_of
from dlboard.plugins.charts._sampling import DEFAULT_MAX_POINTS, MIN_MAX_POINTS, shared_sample_grid
from dlboard.plugins.charts._themed_figure import Figure, plotly_layout, register_themed_graphs, themed_graph
from dlboard.serve import AssetKind, series_color, series_dash, serve_asset

if typing.TYPE_CHECKING:
    from dash import Dash

_BOOKKEEPING_COLS = frozenset({MetricColumn.RUN_ID, MetricColumn.TIMESTAMP_UTC})

READ_NOTE_FACTOR: typing.Final = 4
"""A chart that read more than this many times the points it can draw (`max_points`) says how many it read."""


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


HOVER_JS_PATH: typing.Final = Path(__file__).with_name("line_chart.js")
_HOVER_CSS_PATH: typing.Final = Path(__file__).with_name("line_chart.css")

LEGEND_MAX_HEIGHT: typing.Final = 0.25
"""The most of a chart's plot its legend of runs takes, as a share of it: past that the legend scrolls."""

LEGEND: typing.Final = {
    "orientation": "h",
    "yref": "container",
    "y": 0,
    "yanchor": "bottom",
    "maxheight": LEGEND_MAX_HEIGHT,
}
"""A chart's legend, when it has one: in rows at the foot of the chart, under the x axis' title."""

VALUE_TICKS: typing.Final = ".4~g"
"""A value axis' ticks: four significant digits at most, in exponent form for the very small and very large."""

XAxisType = typing.Literal["number", "category", "date", "time"]
"""How a line chart places its x values: see `LineChartSettings.x_axis_type`."""

YScale = typing.Literal["linear", "log"]
"""How a line chart spaces its values: evenly, or by order of magnitude."""

_PLOTLY_X_TYPE: typing.Final[dict[XAxisType, str]] = {
    "number": "linear",
    "category": "category",
    "date": "date",
    "time": "linear",
}

_TIME_UNITS: typing.Final = (("d", 86400), ("h", 3600), ("min", 60))
"""A "time" axis' units, largest first: it counts in the largest it spans two of, else in seconds."""

_KIND: typing.Final = "line"
"""The kind of a line chart's graph (`themed_graph`), grouped or not."""


class LineRun(BaseModel, frozen=True, extra="forbid"):
    """A run's line, as the hover names it (`line_chart.js`): by its trace's index in the figure."""

    label: str
    dasharray: str
    """Its dash as SVG's `stroke-dasharray`, for the swatch beside its name."""


class LineHover(BaseModel, frozen=True, extra="forbid"):
    """What a line chart's hover reads (`line_chart.js`), carried in its figure's `layout.meta`."""

    title: str
    """The chart's metric, in full: what every value it lists is a value of."""
    x_axis: str
    x_type: XAxisType
    seconds_per_x: float = 1
    """How many seconds a unit of a "time" axis is (`_TIME_UNITS`): it names a logged x as a duration."""
    sync: str | None = None
    """Every line chart of the same `sync` draws the x hovered on this one: its sync group's and x axis' (`RenderContext`)."""
    runs: list[LineRun]
    """A line per trace, in the figure's order; a trace's `customdata`, if any, is its logged values beside smoothed."""


_RAW: typing.Final = "__raw"
"""The suffix of a smoothed run's logged values: its frame column, and its tooltip one (`"<run_id>__raw__y"`)."""


def _smoothed(df: pd.DataFrame, x_axis: str, column: str, weight: float) -> pd.DataFrame:
    """
    `df` with each run's `column` smoothed in x order, and what it logged kept beside it (`column + _RAW`).

    TensorBoard's debiased exponential moving average, which is pandas' `ewm(adjust=True)`: each point a weighted mean of
    the run's points up to it, the latest weighted most. Smoothed here, over every point read, before the line is
    thinned to `max_points`: smoothing the thinned points would draw a different curve at every `max_points`.
    """
    if not weight:
        return df

    def average(values: pd.Series) -> pd.Series:
        return values.ewm(alpha=1 - weight, adjust=True).mean()

    ordered = df.sort_values(["run_id", x_axis])
    return ordered.assign(
        **{f"{column}{_RAW}": ordered[column], column: ordered.groupby("run_id")[column].transform(average)}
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


def _nearest_fill_pivot(df: pd.DataFrame, x_axis: str, column: str) -> pd.DataFrame:
    """
    Pivot `df` (long: `[x_axis, "run_id", column]`) into one row per x that *any* run logged at: a grouped chart's runs.

    Each run gets a column, `"<run_id>__y"`, of its *nearest* logged value at each x, so that runs which logged at
    different x's (different step counts, different sampling) still share a mean at every x (`_run_groups`).

    Filling stops at a run's own first and last logged x: outside that range the run's cells stay
    empty. Otherwise a run that stopped early would show its final value out to the longest run's
    last step, as if it had kept logging it.

    The runs are placed with numpy, once the rows are sorted by run and x, not with a `merge_asof` per run: a chart of
    a few dozen runs paid more for pandas' calls than for the data, a third of drawing a page of line charts (#744).
    """
    ordered = df.sort_values(["run_id", x_axis], kind="stable")
    all_x = ordered[x_axis].drop_duplicates().sort_values().reset_index(drop=True)
    every, logged = _axis_positions(all_x), _axis_positions(ordered[x_axis])
    logged_values = ordered[column].to_numpy(dtype=float)
    run_ids, starts = np.unique(ordered["run_id"].to_numpy(), return_index=True)
    result: dict[str, typing.Any] = {x_axis: all_x}
    for run_id, run in zip(run_ids, np.split(np.arange(len(ordered)), starts[1:]), strict=True):
        xs = logged[run]
        nearest = run[_nearest(xs, every)]
        in_range: np.ndarray = (every >= xs[0]) & (every <= xs[-1])
        result[f"{run_id}__y"] = np.where(in_range, logged_values[nearest], np.nan)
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

    column: str
    x_axis: typing.Annotated[str, LAYERED]
    height: typing.Annotated[int, DISPLAY_SECTION] = 300
    width: typing.Annotated[int | None, DISPLAY_SECTION] = Field(default=None)
    """Overall chart width in px. Leave blank to size it automatically from height."""
    sample: typing.Annotated[bool, ADVANCED_SECTION] = Field(default=True)
    """Downsample each run's series, keeping its peaks and valleys, so huge series stay smooth to render."""
    max_points: typing.Annotated[int, ADVANCED_SECTION] = Field(default=DEFAULT_MAX_POINTS, ge=MIN_MAX_POINTS)
    """Target point count per run when sample is enabled."""
    max_axis_label_chars: typing.Annotated[
        MaxAxisLabelChars, DISPLAY_SECTION, Field(title="Max axis label characters")
    ] = DEFAULT_MAX_AXIS_LABEL_CHARS
    """Longest axis title, in characters. A longer metric name is shortened to its last characters behind an ellipsis, so it stays inside the chart; raise it for a taller or wider chart."""
    x_axis_type: typing.Annotated[XAxisType, DISPLAY_SECTION] = Field(default="number")
    """"number" spaces points by their actual value (step 10 sits 10x as far from 0 as step 1); "category" gives every distinct x value equal spacing regardless of its size; "date" treats the axis as a timestamp (e.g. timestamp_utc), showing real calendar dates; "time" treats it as an elapsed duration in seconds, counted in minutes, hours or days as it spans them, and named as h:mm:ss when hovered."""
    smoothing: typing.Annotated[float, DISPLAY_SECTION, Slider(step=0.01)] = Field(
        default=0.0, ge=0.0, le=0.99
    )
    """Smooths each run's line as TensorBoard does (a debiased moving average): 0 is off, 0.9 smooths a lot. The tooltip names each logged value beside its smoothed one."""
    y_scale: typing.Annotated[YScale, DISPLAY_SECTION] = Field(default="linear")
    """"log" for values spread over orders of magnitude (a loss early and late in training). It can't place a value at or below 0: those are left out, and the chart says how many."""
    group_by: typing.Annotated[str, DISPLAY_SECTION] = Field(default="")
    """A hyperparameter (`lr`): a line per value of it, the mean of its runs in a band from the lowest to the highest. Leave blank for a line per run."""
    max_groups: typing.Annotated[int, ADVANCED_SECTION] = Field(
        default=12, ge=1, le=24, title="Max groups (Group by)"
    )
    """The most groups drawn, in the order of their values: past a dozen the bands are too many to tell apart."""
    legend: typing.Annotated[bool, DISPLAY_SECTION] = False
    """A legend of the runs under the plot. Off, the plot keeps the chart's height: hovering names every run, and the run table shows each in its color."""

    @model_validator(mode="after")
    def _distinct_axes(self) -> typing.Self:
        not_against_itself(self.column, self.x_axis)
        return self


@dataclasses.dataclass(frozen=True)
class _Lines:
    """The lines a chart draws, however it draws them: each run's points, smoothed and thinned, long (`[x_axis, "run_id", column]`)."""

    points: pd.DataFrame
    notes: list[dmc.Text]


def _lines(parameters: LineChartSettings, dataframe: pd.DataFrame) -> _Lines | dmc.Stack:
    """The runs' points as the axes place them, smoothed and thinned; or what the chart says instead, if there are none."""
    x_col = parameters.x_axis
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
        return nothing_to_place(parameters.column, x_col)

    plotted = dataframe.loc[has_x, ["run_id", "step", parameters.column]].assign(**{x_col: x_values[has_x]})
    has_value = plotted[parameters.column].notna()
    read = has_value.sum()
    df = plotted.loc[has_value].groupby([x_col, "run_id"], as_index=False)[[parameters.column]].mean()
    df, notes = _placeable(df, parameters.column, parameters.y_scale)
    df = _smoothed(df, x_col, parameters.column, parameters.smoothing)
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
            | {parameters.column}
        )
        wide = dataframe.loc[has_x, ["run_id", *value_cols]].assign(**{x_col: x_values[has_x]})
        if wide.duplicated(["run_id", x_col]).any():
            wide = wide.groupby(["run_id", x_col], as_index=False).mean()
        grid = shared_sample_grid(
            wide, x_col=x_col, group_col="run_id", value_cols=value_cols, max_points=parameters.max_points
        )
        df = df.merge(grid, on=["run_id", parameters.x_axis], how="inner")
    if df.empty:  # every value was one a log scale can't place
        return titled(parameters.column, nothing_to_place(parameters.column, x_col), *notes)
    if read > READ_NOTE_FACTOR * parameters.max_points:
        notes.append(_read_note(read, len(df)))
    return _Lines(points=df, notes=notes)


def _time_unit(x: pd.Series) -> tuple[str, float]:
    """The largest of `_TIME_UNITS` a "time" axis reaches two of, and its seconds; else seconds."""
    reach = float(x.abs().max())
    return next(((name, seconds) for name, seconds in _TIME_UNITS if reach >= 2 * seconds), ("s", 1))


def _run_traces(
    points: pd.DataFrame, parameters: LineChartSettings, run_names: dict[typing.Any, typing.Any]
) -> tuple[list[Figure], list[LineRun]]:
    """
    A trace per run, of only the points it logged, and how the hover names it.

    A run with one point (an x-axis its values share, like a learning rate that never changes) has no line to draw, so
    it is drawn as the dot it is. A smoothed run carries what it logged as its `customdata`, for the hover to name.
    """
    raw = f"{parameters.column}{_RAW}"
    traces: list[Figure] = []
    runs: list[LineRun] = []
    for _, run in points.sort_values(["run_id", parameters.x_axis]).groupby("run_id", sort=True):
        run_id = int(run["run_id"].to_numpy()[0])
        color, dash = series_color(run_id), series_dash(run_id)
        label = str(run_names.get(run_id, f"Run {run_id}"))
        traces.append(
            {
                "type": "scatter",
                "mode": "lines" if len(run) > 1 else "markers",
                "name": label,
                "x": run[parameters.x_axis].tolist(),
                "y": run[parameters.column].tolist(),
                "line": {"color": color, "dash": dash.plotly, "width": 1.5},
                "marker": {"color": color, "size": 6},
                **({"customdata": run[raw].tolist()} if raw in run.columns else {}),
            }
        )
        runs.append(LineRun(label=label, dasharray=dash.dasharray))
    return traces, runs


def _grouped(
    parameters: LineChartSettings, dataframe: pd.DataFrame, points: pd.DataFrame
) -> tuple[list[Figure], list[dmc.Text]]:
    """The runs grouped by `group_by`'s value: a band and a mean line per group (`_run_groups`), and what it says."""
    groups = groups_of(dataframe, parameters.group_by)
    pivot = _nearest_fill_pivot(points, x_axis=parameters.x_axis, column=parameters.column)
    traces, left_out = grouped_traces(
        pivot, parameters.x_axis, groups, parameters.group_by, parameters.max_groups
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
    ]
    return traces, notes


def _drawn(parameters: LineChartSettings, dataframe: pd.DataFrame, context: RenderContext) -> dmc.Stack:
    """
    A line per run, or with `group_by` a band and a mean line per group of runs, with Plotly.

    A line per run is hovered by `line_chart.js` (`LineHover`), which lists every run at the hovered x and follows the
    pointer on every chart of its sync group along the same x axis; a group's lines by Plotly's own hover.
    """
    if dataframe.empty:
        return nothing_logged(parameters.column)
    # `dataframe` is the caller's (a chart's own frame, but a test or a plugin may share one), so this works
    # on the few columns it needs and never writes to it. A run with no name in the merged dataframe (an older,
    # pre-auto-naming row -- see `RUN_NAME_COLUMN`) falls back to its bare id, same as everywhere else that reads
    # `run.name`.
    run_names: dict[typing.Any, typing.Any] = (
        dataframe.drop_duplicates("run_id").set_index("run_id")[RUN_NAME_COLUMN].to_dict()
        if RUN_NAME_COLUMN in dataframe.columns
        else {}
    )
    lines = _lines(parameters, dataframe)
    if not isinstance(lines, _Lines):
        return lines
    points, x_axis = lines.points, parameters.x_axis
    # An x that reads as a time is placed as one, whatever the axis was set to.
    x_type = "date" if pd.api.types.is_datetime64_any_dtype(points[x_axis]) else parameters.x_axis_type
    unit, seconds_per_x = _time_unit(points[x_axis]) if x_type == "time" else ("", 1)
    if seconds_per_x != 1:
        points = points.assign(**{x_axis: points[x_axis] / seconds_per_x})
    x_title = fit_axis_label(x_axis, parameters.max_axis_label_chars)
    notes: list[dmc.Text] = []
    if parameters.group_by:
        traces, notes = _grouped(parameters, dataframe, points)
        hover: dict[str, typing.Any] = {"hovermode": "x unified"}
    else:
        traces, runs = _run_traces(points, parameters, run_names)
        meta = LineHover(
            title=parameters.column,
            x_axis=x_axis,
            x_type=x_type,
            seconds_per_x=seconds_per_x,
            runs=runs,
            sync=f"{context.sync_group}:{x_axis}" if context.sync_group else None,
        )
        hover = {"hovermode": False, "meta": meta.model_dump(mode="json")}
    raw = json.dumps([context.chart_id, parameters.model_dump()], sort_keys=True)
    instance = hashlib.shake_256(raw.encode()).hexdigest(8)
    layout = plotly_layout(
        parameters.height,
        xaxis={"type": _PLOTLY_X_TYPE[x_type], "title": {"text": f"{x_title} ({unit})" if unit else x_title}},
        yaxis={"type": parameters.y_scale, "tickformat": VALUE_TICKS},
        showlegend=parameters.legend or bool(parameters.group_by),
        legend=LEGEND,
        # A chart zoomed into stays zoomed as live updates draw it again.
        uirevision=instance,
        **hover,
    )
    graph = themed_graph(_KIND, instance, {"data": traces, "layout": layout}, parameters.height)
    return titled(parameters.column, graph, *notes, *lines.notes)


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
        return _drawn(parameters, dataframe, context)

    @classmethod
    @typing.override
    def render(cls, parameters: LineChartSettings, dataframe: pd.DataFrame) -> dmc.Stack:
        return _drawn(parameters, dataframe, DEFAULT_RENDER_CONTEXT)

    @classmethod
    @typing.override
    def data_request(cls, parameters: LineChartSettings) -> DataRequest:
        hparams = frozenset({parameters.group_by} if parameters.group_by else ())
        return DataRequest(metrics=frozenset({parameters.column, parameters.x_axis}), hparams=hparams)

    @classmethod
    @typing.override
    def natural_width(cls, parameters: LineChartSettings) -> int:
        return parameters.width or round(parameters.height * 16 / 9)

    @classmethod
    @typing.override
    def field_column_kinds(cls) -> dict[str, ColumnKind]:
        return {"column": ColumnKind.METRIC, "x_axis": ColumnKind.METRIC, "group_by": ColumnKind.HPARAM}


def plug(app: Dash) -> None:
    """
    Plugin.

    Registers this chart type, its graphs' theming, and the script and styles of its hover (`line_chart.js`), served
    from this app instance only via `serve_asset`.
    """
    LineChart.register(allow_override=True)
    register_themed_graphs(app, _KIND)
    serve_asset(app, AssetKind.SCRIPT, HOVER_JS_PATH.name, HOVER_JS_PATH.read_bytes())
    serve_asset(app, AssetKind.STYLESHEET, _HOVER_CSS_PATH.name, _HOVER_CSS_PATH.read_bytes())
