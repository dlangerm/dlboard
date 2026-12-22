"""A line chart."""

from __future__ import annotations

import contextlib
import dataclasses
import itertools
import typing
from pathlib import Path

import dash_mantine_components as dmc
import numpy as np
import pandas as pd
from dash import html
from pydantic import BaseModel, Field, model_validator

from dlboard import models
from dlboard.plugins.charts._axis_label import (
    DEFAULT_MAX_AXIS_LABEL_CHARS,
    VALUE_AXIS_WIDTH,
    MaxAxisLabelChars,
    fit_axis_label,
)
from dlboard.plugins.charts._chart_title import AXIS_TITLE_OVERHANG, titled
from dlboard.plugins.charts._chart_tooltip import TOOLTIP_PROPS, serve_chart_tooltip
from dlboard.plugins.charts._empty_chart import nothing_logged, nothing_to_place
from dlboard.plugins.charts._grouping import column_as_metrics, metric_columns, metric_labels, names_several
from dlboard.plugins.charts._instance import chart_instance
from dlboard.plugins.charts._left_out import left_out_note
from dlboard.plugins.charts._legend import Legend, runs_legend
from dlboard.plugins.charts._run_groups import RunValues, grouped_traces, groups_of, nearest_filled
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
    from dash.development.base_component import Component

_BOOKKEEPING_COLS = frozenset({models.MetricColumn.RUN_ID, models.MetricColumn.TIMESTAMP_UTC})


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
"""The suffix of a smoothed run's logged value, or the highest in its slice: its cell in a row (`"<run_id>__raw"`)."""
_LOWEST: typing.Final = "__low"
"""The suffix of the lowest value in a slice of a smoothed run's steps, in the row its smoothed one is in."""
_SLICE: typing.Final = "__slice"
"""The suffix of what marks a point as the end of a slice of a run's steps, which the run's point before it starts."""
_VALUE: typing.Final = "__value__"
"""A line's values, in the frame its lines are drawn from, whichever metric they are of."""
_LINE: typing.Final = "__line__"
"""Which line (`_Line.key`) a point of that frame is on."""
_LOW: typing.Final = "__low__"
"""The lowest value logged in the slice a point of that frame stands for; missing for a value logged at its x."""
_HIGH: typing.Final = "__high__"
"""The highest there; for a smoothed line of values logged at their x, the value itself."""
_FROM: typing.Final = "__from__"
"""The x that slice starts at: the point's own is where it ends."""

type _Rows = dict[float | str, dict[str, float | str]]
"""The rows a chart is sent, by their x: each its x and the value of each line logged there."""


def _sliced(points: pd.DataFrame) -> pd.Series:
    """Which of `points` stand for a slice of their run's steps: none has the columns of one if no run was sliced."""
    return points[_LOW].notna() if _LOW in points.columns else pd.Series(data=False, index=points.index)


def _smoothed(points: pd.DataFrame, x_axis: str, weight: float) -> pd.DataFrame:
    """
    `points` with each line's value smoothed in x order, and what it logged kept beside it (`_HIGH`).

    TensorBoard's debiased exponential moving average, which is pandas' `ewm(adjust=True)`: each point a weighted mean of
    the run's points up to it, the latest weighted most. Smoothed here, over every point read, before the line is
    thinned to `max_points`: smoothing the thinned points would draw a different curve at every `max_points`.
    A sliced line is smoothed already, over every value it logged (`MetricReductions.slice_average`).
    """
    if not weight:
        return points
    whole = ~_sliced(points)
    if not whole.any():
        return points

    def average(values: pd.Series) -> pd.Series:
        return values.ewm(alpha=1 - weight, adjust=True).mean()

    logged = points[whole].sort_values([_LINE, x_axis])
    smoothed = logged.assign(
        **{_HIGH: logged[_VALUE], _VALUE: logged.groupby(_LINE)[_VALUE].transform(average)}
    )
    return smoothed if whole.all() else pd.concat([smoothed, points[~whole]], ignore_index=True)


def _placeable(
    points: pd.DataFrame, y_scale: YScale, *, by_average: bool
) -> tuple[pd.DataFrame, list[dmc.Text]]:
    """
    The `points` a `y_scale` axis can place, and a note of how many it can't: a log axis has no 0 or below.

    A slice drawn from its lowest value to its highest, not `by_average`, is drawn at its highest alone if
    only that can be placed. Such a slice has one value or more at or below 0, so the note says "at least".
    """
    match y_scale:
        case "linear":
            return points, []
        case "log":
            placeable, sliced = points[_VALUE] > 0, _sliced(points)
            left_out = (~placeable).sum()
            if sliced.any() and not by_average:
                half_placed = placeable & (points[_LOW] <= 0)
                left_out += half_placed.sum()
                points = points.assign(
                    **{column: points[column].mask(half_placed) for column in (_LOW, _FROM)}
                )
            note = f"{'at least ' if sliced.any() else ''}{left_out:,} values at or below 0 left out: a log scale can't place them"
            return points[placeable], [dmc.Text(note, size="xs", c="dimmed")] if left_out else []


def _y_axis_props(y_scale: YScale) -> dict[str, typing.Any]:
    """The value axis: its width and tick format, and for a log scale the scale and a domain of the data's own range."""
    props: dict[str, typing.Any] = {
        "width": VALUE_AXIS_WIDTH,
        "tickFormatter": {"function": "lineChartValueTick"},
    }
    match y_scale:
        case "linear":
            return props
        case "log":
            return props | {"scale": "log", "domain": ["auto", "auto"], "allowDataOverflow": True}


def _rows(points: pd.DataFrame, x_axis: str, *, smoothed: bool) -> list[dict[str, float | str]]:
    """
    A row per x that *any* line has a point at, holding only the lines logged there, each under its `_Line.key`.

    Runs routinely log at different x's, so most rows are of a line or two: a cell for every line in every one
    of them was most of what a chart sent. The line is drawn straight between a run's own points (Mantine's
    `connectNulls`), and the tooltip finds each run's nearest one in the browser (`line_chart_tooltip.js`),
    from these rows. A `smoothed` run's logged value is beside its smoothed one (`key + _RAW`). A slice is
    drawn from its lowest value, where it starts, to its highest, where it ends, marked there (`key + _SLICE`)
    for the tooltip to name both. A smoothed run has a point where it ends, with its lowest value beside the
    others (`key + _LOWEST`).
    """
    cells = [(points, x_axis, _VALUE, "")]
    if smoothed:
        cells.append((points, x_axis, _HIGH, _RAW))
    if (sliced := _sliced(points)).any():
        slices = points[sliced]
        # A slice of a single step is its highest value alone.
        spread = slices[slices[_FROM] != slices[x_axis]]
        cells += (
            [(slices, x_axis, _LOW, _LOWEST)]
            if smoothed
            else [(spread, _FROM, _LOW, ""), (spread.assign(**{_SLICE: 1}), x_axis, _SLICE, _SLICE)]
        )
    every = pd.concat([placed[x] for placed, x, *_ in cells]).drop_duplicates().sort_values()
    rows: _Rows = {x: {x_axis: x} for x in every.tolist()}
    for placed, x, value, suffix in cells:
        _fill(rows, placed.sort_values(x, kind="stable"), x, value, suffix)
    return list(rows.values())


def _fill(rows: _Rows, points: pd.DataFrame, x: str, value: str, suffix: str) -> None:
    """
    Put the `value` of each of `points` (in the order of `x`) in the row of its `x`, under its line and `suffix`.

    The browser takes an object a row, holding its own lines alone, which no frame can say: so this steps
    through the rows, but fills each at once, from the stretch of the columns that is at its x.
    """
    starts = np.flatnonzero(~points[x].duplicated())
    line, keys = pd.factorize(points[_LINE])
    names: list[str] = np.array([f"{key}{suffix}" for key in keys], dtype=object)[line].tolist()
    cells = points[value].tolist()
    ends = itertools.pairwise([*starts.tolist(), len(cells)])
    for at, (start, end) in zip(points[x].iloc[starts].tolist(), ends, strict=True):
        rows[at].update(zip(names[start:end], cells[start:end], strict=True))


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

    metrics: models.NamePatternList = Field(min_length=1)
    """The metrics to draw, a line for each run of each: names, and patterns (`train/loss_*`) for many at once."""
    x_axis: typing.Annotated[str, models.LAYERED]
    height: typing.Annotated[int, models.DISPLAY_SECTION] = 300
    width: typing.Annotated[int | None, models.DISPLAY_SECTION] = Field(default=None)
    """Overall chart width in px. Leave blank to size it automatically from height."""
    sample: typing.Annotated[bool, models.ADVANCED_SECTION] = Field(default=True)
    """Downsample each run's series, keeping its peaks and valleys, so huge series stay smooth to render."""
    max_points: typing.Annotated[int, models.ADVANCED_SECTION] = Field(
        default=DEFAULT_MAX_POINTS, ge=MIN_MAX_POINTS
    )
    """Target point count per run when sample is enabled. A run of more values is drawn through the lowest and the highest in each of half as many slices of its steps, so its every spike shows. A panel cuts its runs once, as finely as the finest of its charts asks. Of runs that logged more values together than one chart reads (`DLBOARD_MAX_METRIC_VALUES`), the newest are drawn, and the chart says how many are not."""
    max_axis_label_chars: typing.Annotated[
        MaxAxisLabelChars, models.DISPLAY_SECTION, Field(title="Max axis label characters")
    ] = DEFAULT_MAX_AXIS_LABEL_CHARS
    """Longest axis title, in characters. A longer metric name is shortened to its last characters behind an ellipsis, so it stays inside the chart; raise it for a taller or wider chart."""
    x_axis_type: typing.Annotated[
        typing.Literal["number", "category", "date", "time"], models.DISPLAY_SECTION
    ] = Field(default="number")
    """"number" spaces points by their actual value (step 10 sits 10x as far from 0 as step 1); "category" gives every distinct x value equal spacing regardless of its size; "date" treats the axis as a timestamp (e.g. timestamp_utc), showing real calendar dates; "time" treats it as an elapsed duration in seconds, showing it as h:mm:ss."""
    smoothing: typing.Annotated[float, models.DISPLAY_SECTION, models.Slider(step=0.01)] = Field(
        default=0.0, ge=0.0, le=0.99
    )
    """Smooths each run's line as TensorBoard does (a debiased moving average): 0 is off, 0.9 smooths a lot. The tooltip names each logged value beside its smoothed one."""
    y_scale: typing.Annotated[YScale, models.DISPLAY_SECTION] = Field(default="linear")
    """"log" for values spread over orders of magnitude (a loss early and late in training). It can't place a value at or below 0: those are left out, and the chart says how many."""
    group_by: typing.Annotated[str, models.DISPLAY_SECTION] = Field(default="")
    """A hyperparameter (`lr`): a line per value of it, the mean of its runs in a band from the lowest to the highest. Leave blank for a line per run."""
    legend: typing.Annotated[Legend, models.DISPLAY_SECTION] = Legend.AUTO
    """"auto" names the groups with Group by, and draws no legend of a line per run: the run table keys each run by its color, and the tooltip names it."""
    max_groups: typing.Annotated[int, models.ADVANCED_SECTION] = Field(
        default=12, ge=1, le=24, title="Max groups (Group by)"
    )
    """The most groups drawn, in the order of their values: past a dozen the bands are too many to tell apart."""
    max_metrics: typing.Annotated[int, models.ADVANCED_SECTION] = Field(
        default=DEFAULT_MAX_METRICS, ge=1, le=24
    )
    """The most metrics drawn, in the order they are named: each is a color of its own, and past a dozen they are too many to tell apart."""

    @model_validator(mode="before")
    @classmethod
    def _column_is_one_metric(cls, data: object) -> object:  # dlboard-ignore[forbid-string-ignore]
        return column_as_metrics(data)

    @model_validator(mode="before")
    @classmethod
    def _no_read_sample_size(cls, data: object) -> object:  # dlboard-ignore[forbid-string-ignore]
        """A chart saved while a long run was drawn from a sample may say how large: every value is read now."""
        if isinstance(data, dict):
            return {name: value for name, value in data.items() if name != "read_sample_size"}
        return data

    @model_validator(mode="after")
    def _distinct_axes(self) -> typing.Self:
        for metric in self.metrics:
            not_against_itself(metric, self.x_axis)
        if self.group_by and names_several(self.metrics):
            msg = "Group by draws the bands of one metric: name one, or leave Group by blank"
            raise ValueError(msg)
        return self

    @property
    def slice_average(self) -> float | None:
        """What it draws of a slice: its average smoothed so (0: its mean); `None` for its lowest and highest."""
        return self.smoothing or (0.0 if self.group_by else None)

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
    """What the rows and the tooltip call it: its run's id, or with several metrics the run's and metric's."""


@dataclasses.dataclass(frozen=True)
class _Lines:
    """The lines a chart draws, however it draws them: each run's points."""

    points: pd.DataFrame
    """
    A row each: its x, the line it is on (`_LINE`) and its value there (`_VALUE`), no two of a line at one x.

    One that stands for a slice of the run's steps has where it starts (`_FROM`), and its lowest and highest
    value.
    """
    lines: list[_Line]
    metrics: list[str]
    """The metrics drawn: a color each, when there are several."""
    notes: list[Component]
    single_point: bool
    """Whether a run has a single point, drawn as a dot: there is no line to draw of it."""


def _slices(
    dataframe: pd.DataFrame, x_col: str, x_values: pd.Series, metric: str, average: float | None
) -> pd.DataFrame:
    """
    A row for each slice of each run whose `metric` was sliced: its x, `_FROM`, `_LOW`, `_HIGH` and what is drawn of it.

    The frame has a slice's lowest value on one row and its highest on another, in step order, so a run's
    first of either are of its first slice, and so on (a slice of one step has both on one row).
    """
    low = models.slice_low_column(metric)
    if low not in dataframe.columns:
        return pd.DataFrame(columns=[x_col, "run_id", metric, _LOW, _HIGH, _FROM])
    placed = dataframe.assign(**{x_col: x_values}).sort_values(["run_id", models.MetricColumn.STEP])
    starts = placed[placed[low].notna()]
    ends = placed[placed[metric].notna() & placed["run_id"].isin(starts["run_id"])]
    return pd.DataFrame(
        {
            x_col: ends[x_col].to_numpy(),
            "run_id": ends["run_id"].to_numpy(),
            metric: ends[
                metric if average is None else models.slice_average_column(metric, average)
            ].to_numpy(),
            _LOW: starts[low].to_numpy(),
            _HIGH: ends[metric].to_numpy(),
            _FROM: starts[x_col].to_numpy(),
        }
    )


def _points(
    dataframe: pd.DataFrame, x_col: str, x_values: pd.Series, metrics: list[str], average: float | None
) -> tuple[pd.DataFrame, dict[str, _Line]]:
    """
    Each line's points, its run's mean at each x, as `_VALUE` on the line `_LINE`; and the lines, by `_Line.key`.

    A chart of one metric keys its lines by their runs alone, as it always did.

    A long series is a point for each slice of its steps (`MetricReduction.SLICED`), at the slice's end: its
    value is the slice's `average` (`MetricReductions.slice_average`), or its highest if none is drawn.
    """
    per_metric: list[pd.DataFrame] = []
    lines: dict[str, _Line] = {}
    for index, metric in enumerate(metrics):
        logged = dataframe[["run_id", metric]].assign(**{x_col: x_values}).dropna(subset=[x_col, metric])
        slices = _slices(dataframe, x_col, x_values, metric, average)
        whole = logged[~logged["run_id"].isin(slices["run_id"])]
        means = whole.groupby([x_col, "run_id"], as_index=False)[[metric]].mean()
        if len(slices):
            means = pd.concat([means, slices], ignore_index=True)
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


def _left_out(dataframe: pd.DataFrame, metric: str, x_col: str) -> set[int]:
    """The runs with a line of `metric` to draw, if it had been read, or what it is drawn against had (`left_out_column`)."""

    def runs_with(*columns: str) -> set[int]:
        present = [column for column in columns if column in dataframe.columns]
        return set[int](dataframe.loc[dataframe[present].notna().any(axis=1), "run_id"])

    unread = models.left_out_column(metric)
    if x_col in models.MetricColumn:
        return runs_with(unread)
    x_unread = models.left_out_column(x_col)
    return runs_with(unread, x_unread) & runs_with(metric, unread) & runs_with(x_col, x_unread)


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

    average = parameters.slice_average
    df, known = _points(dataframe, x_col, x_values, metrics, average)
    # What a sliced series was read as is what is drawn of it: only the others can be read for more than that.
    read = (~_sliced(df)).sum()
    df = _smoothed(df, x_col, parameters.smoothing)
    df, placed = _placeable(df, parameters.y_scale, by_average=average is not None)
    left_out = [(run_id, metric) for metric in metrics for run_id in _left_out(dataframe, metric, x_col)]
    several = len(metrics) > 1
    notes: list[Component] = [*left_out_note(dataframe, left_out, len(known), several=several), *placed]
    if len(named) > len(metrics):
        notes.append(
            dmc.Text(
                f"{len(named) - len(metrics)} more metrics not drawn: raise max_metrics",
                size="xs",
                c="dimmed",
            )
        )
    sliced = _sliced(df)
    if parameters.sample and not sliced.all():
        # Sample against every sibling metric column sharing this x-axis, not just this
        # chart's own -- so every chart in the panel picks the same x-values and stays
        # aligned when synced, regardless of which metric each one plots.
        value_cols = sorted(
            {
                str(c)
                for c, dtype in dataframe.dtypes.items()
                if c not in _BOOKKEEPING_COLS
                and c != x_col
                and not str(c).startswith(models.SLICE_COLUMN_PREFIX)
                and pd.api.types.is_numeric_dtype(dtype)
            }
            | set(metrics)
        )
        wide = dataframe.loc[has_x, ["run_id", *value_cols]].assign(**{x_col: x_values[has_x]})
        if wide.duplicated(["run_id", x_col]).any():
            wide = wide.groupby(["run_id", x_col], as_index=False).mean()
        grid = shared_sample_grid(
            wide, x_col=x_col, group_col="run_id", value_cols=value_cols, max_points=parameters.max_points
        )
        # A slice is drawn already as far apart as the chart's points are.
        picked = df[~sliced].merge(grid, on=["run_id", x_col], how="inner")
        df = pd.concat([picked, df[sliced]], ignore_index=True) if sliced.any() else picked
    if df.empty:  # every value was one a log scale can't place
        return titled(parameters.title, nothing_to_place(parameters.title, x_col), *notes)
    if read > READ_NOTE_FACTOR * parameters.max_points:
        notes.append(_read_note(read, len(df)))
    return _Lines(
        points=df,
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
    points = lines.points
    groups = groups_of(dataframe[dataframe["run_id"].isin(points["run_id"])], parameters.group_by)
    if parameters.smoothing or not _sliced(points).any():
        values = RunValues(*[nearest_filled(points, parameters.x_axis, _LINE, _VALUE)] * 3)
    else:
        # A slice's mean, in a band of all that was logged in it. On a log axis, its lowest value can be one
        # it can't place.
        ends = points[[_LOW, _HIGH]].where(
            lambda logged: logged > (0 if parameters.y_scale == "log" else -np.inf)
        )
        drawn = points.assign(**{end: ends[end].fillna(points[_VALUE]) for end in (_LOW, _HIGH)})
        values = RunValues(
            *(nearest_filled(drawn, parameters.x_axis, _LINE, column) for column in (_LOW, _VALUE, _HIGH))
        )
    traces, left_out = grouped_traces(
        values,
        parameters.x_axis,
        groups,
        parameters.group_by,
        parameters.max_groups,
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


class LineChart(models.ChartType[LineChartSettings, pd.DataFrame, dmc.Stack], frozen=True, extra="forbid"):
    """a line chart."""

    name: typing.ClassVar[str] = "line"

    @typing.override
    @classmethod
    def parameter_type(cls) -> type[LineChartSettings]:
        return LineChartSettings

    @classmethod
    @typing.override
    def render(cls, parameters: LineChartSettings, dataframe: pd.DataFrame) -> dmc.Stack:
        return cls.render_in(parameters, dataframe, models.DEFAULT_RENDER_CONTEXT)

    @classmethod
    @typing.override
    def render_in(
        cls, parameters: LineChartSettings, dataframe: pd.DataFrame, context: models.RenderContext
    ) -> dmc.Stack:
        """A line per run, or with `group_by` a band and a mean line per group of runs (`_run_groups`)."""
        if dataframe.empty:
            return nothing_logged(parameters.title)
        if parameters.group_by:
            return _grouped(parameters, dataframe, context.chart_id)
        # `dataframe` is the caller's (a chart's own frame, but a test or a plugin may share one), so this works
        # on the few columns it needs and never writes to it.
        # Captured before the columns below are sliced down to just the plotted ones, and before `_points`
        # builds a frame of its own -- `run_name` doesn't survive either. A run with no name in the merged
        # dataframe (an older, pre-auto-naming row -- see `models.RUN_NAME_COLUMN`) falls back to its bare id,
        # same as everywhere else that reads `run.name`.
        run_names: dict[typing.Any, typing.Any] = (
            dataframe.drop_duplicates("run_id").set_index("run_id")[models.RUN_NAME_COLUMN].to_dict()
            if models.RUN_NAME_COLUMN in dataframe.columns
            else {}
        )
        lines = _lines(parameters, dataframe)
        if not isinstance(lines, _Lines):
            return lines
        notes, has_single_point_run = lines.notes, lines.single_point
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

        plot_id = {"type": "line-chart", "instance": chart_instance(context.chart_id, parameters)}
        plot = dmc.LineChart(
            id=plot_id,
            h=chart_height(parameters.height),
            mb=AXIS_TITLE_OVERHANG if notes else None,
            data=_rows(lines.points, parameters.x_axis, smoothed=bool(parameters.smoothing)),  # pyrefly: ignore [bad-argument-type]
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
            # gets the axis name, the series and the chart's id: it lists every run with a value near the
            # hovered x, not only those with a point at it (all Recharts' own payload has), so it reads the
            # chart's rows, by its id.
            tooltipProps={
                **TOOLTIP_PROPS,
                "content": {"function": _TOOLTIP_CONTENT},
                "labelFormatter": {"function": label_formatter},
                "xAxisName": parameters.x_axis,
                "chartTitle": parameters.title,
                "series": series,
                "chartId": plot_id,
            },
            # syncMethod="value" matches synced charts by x-axis value rather than
            # array index — needed because sampled/unsampled charts (or charts
            # sampled at different rates) don't share row counts, so index-based
            # sync (Recharts' default) lines up the wrong points across charts.
            #
            # Recharts' default margins are too tight for the ticks at the edges, which crowd the plot area
            # (and the next chart over, once several sit side by side); give every edge breathing room.
            lineChartProps={
                "syncId": parameters.x_axis,
                "syncMethod": "value",
                "margin": {"left": 10, "right": 20, "top": 10, "bottom": 10},
            },
        )
        return titled(parameters.title, plot, *notes)

    @classmethod
    @typing.override
    def data_request(cls, parameters: LineChartSettings) -> models.DataRequest:
        hparams = frozenset({parameters.group_by} if parameters.group_by else ())
        # A thinned line over the steps (or their times) is drawn through slices of them. Against another metric it reads
        # every step, of as many runs: the extremes of a slice of each would pair values that were not logged together.
        sampled = parameters.sample and parameters.x_axis in (
            models.MetricColumn.STEP,
            models.MetricColumn.TIMESTAMP_UTC,
        )
        metrics = models.KeyPatterns(tuple(parameters.metrics))
        return models.DataRequest(
            metrics=metrics.exact | {parameters.x_axis},
            metric_patterns=metrics.wildcards,
            hparams=hparams,
            reductions=(
                models.MetricReductions(
                    default=models.MetricReduction.SLICED,
                    slices=parameters.max_points // 2,  # each drawn through two points
                    slice_average=parameters.slice_average,
                )
                if sampled
                else models.MetricReductions(default=models.MetricReduction.NEWEST_RUNS)
            ),
        )

    @classmethod
    @typing.override
    def natural_width(cls, parameters: LineChartSettings) -> int:
        return parameters.width or round(parameters.height * 16 / 9)

    @classmethod
    @typing.override
    def field_column_kinds(cls) -> dict[str, models.ColumnKind]:
        return {
            "metrics": models.ColumnKind.METRIC,
            "x_axis": models.ColumnKind.METRIC,
            "group_by": models.ColumnKind.HPARAM,
        }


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
