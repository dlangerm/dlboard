"""A bar chart that compares an aggregated metric across groups (e.g. accuracy by hidden size), a bar for each run in each group."""

from __future__ import annotations

import contextlib
import typing
from collections import Counter
from pathlib import Path

import dash_mantine_components as dmc
import pandas as pd
from pydantic import BaseModel, Field, model_validator

from dlboard.models import (
    DISPLAY_SECTION,
    LAYERED,
    RUN_NAME_COLUMN,
    ChartType,
    ColumnKind,
    DataRequest,
    KeyPatterns,
    MetricColumn,
    MetricReduction,
    MetricReductions,
    NamePatternList,
)
from dlboard.plugins.charts._axis_label import (
    DEFAULT_MAX_AXIS_LABEL_CHARS,
    VALUE_AXIS_WIDTH,
    MaxAxisLabelChars,
    fit_axis_label,
)
from dlboard.plugins.charts._chart_title import titled
from dlboard.plugins.charts._chart_tooltip import TOOLTIP_PROPS, serve_chart_tooltip
from dlboard.plugins.charts._empty_chart import nothing_logged, nothing_to_place
from dlboard.plugins.charts._grouping import frame_column, latest_per_run, metric_columns
from dlboard.plugins.charts._legend import Legend, runs_legend
from dlboard.plugins.charts.line_chart import not_against_itself
from dlboard.serve import AssetKind, series_color, serve_asset

if typing.TYPE_CHECKING:
    from dash import Dash

_TOOLTIP_JS_PATH = Path(__file__).with_name("bar_chart_tooltip.js")
_GROUP: typing.Final = "__group__"
"""The column of the group each bar is in: its x value, whatever that is the value of, or its metric's name."""
_VALUE: typing.Final = "__value__"
"""The column of each run's bar in its group, whichever metric it is of."""
_METRIC_TICK: typing.Final = "metric"
"""What a group of metrics is keyed by in the chart's rows, where the groups are not the values of an x axis."""
Aggregation = typing.Literal["latest", "mean", "median", "min", "max", "sum", "count"]


class BarChartSettings(BaseModel, frozen=True, extra="forbid", use_attribute_docstrings=True):
    """Bar chart settings."""

    metrics: NamePatternList = Field(min_length=1)
    """The metrics to aggregate onto the bars: names, and patterns (`test/f1/*`) for many at once."""
    x_axis: typing.Annotated[str, LAYERED] = ""
    """
    The metric or hyperparameter key to group bars by, e.g. "hidden_size": a group for each value, with a bar in it for each
    run that has it; `run_id` for a bar per run. Blank for a group for each metric, named by what a pattern's `*` or `#`
    stood for in it (`test/f1/*`: a group for each class), as it must be for more than one metric.
    """
    aggregation: Aggregation = Field(default="latest")
    """How to combine a run's values in one group into its bar: its last-logged value ("latest", which reads no more than that), or an aggregate of every one it logged there."""
    orientation: typing.Annotated[typing.Literal["horizontal", "vertical"], DISPLAY_SECTION] = Field(
        default="horizontal"
    )
    """horizontal draws upright bars with groups along the x-axis (the default); vertical draws sideways bars with groups along the y-axis."""
    sort: typing.Annotated[typing.Literal["none", "ascending", "descending"], DISPLAY_SECTION] = Field(
        default="ascending"
    )
    """Order bars by x_axis value -- numerically if every group parses as a number, alphabetically otherwise. 'none' keeps groups in first-seen order."""
    x_axis_type: typing.Annotated[typing.Literal["auto", "number", "category", "date"], DISPLAY_SECTION] = (
        Field(default="auto")
    )
    """How to interpret x_axis values for sorting/parsing: "auto" detects numbers vs text (the previous behavior); "number" and "date" force numeric/timestamp parsing even when values look like text; "category" always sorts/groups them as plain text, e.g. to keep "v2" before "v10" instead of numeric order."""
    legend: typing.Annotated[Legend, DISPLAY_SECTION] = Legend.AUTO
    """"auto" draws no legend of the runs: the run table keys each run by its color, and the tooltip names it."""
    height: typing.Annotated[int, DISPLAY_SECTION] = 300
    width: typing.Annotated[int | None, DISPLAY_SECTION] = Field(default=None)
    """Overall chart width in px. Leave blank to size it automatically from height."""
    max_axis_label_chars: typing.Annotated[
        MaxAxisLabelChars, DISPLAY_SECTION, Field(title="Max axis label characters")
    ] = DEFAULT_MAX_AXIS_LABEL_CHARS
    """Longest axis title, in characters. A longer metric name is shortened to its last characters behind an ellipsis, so it stays inside the chart; raise it for a taller or wider chart."""

    @model_validator(mode="before")
    @classmethod
    def _column_is_one_metric(cls, data: object) -> object:  # dlboard-ignore[forbid-string-ignore]
        """A bar chart saved before it drew several metrics named its one as `column`."""
        if isinstance(data, dict) and "column" in data:
            saved = typing.cast("dict[str, object]", data)
            return {**{k: v for k, v in saved.items() if k != "column"}, "metrics": [saved["column"]]}
        return data

    @model_validator(mode="after")
    def _distinct_axes(self) -> typing.Self:
        for metric in self.metrics:
            not_against_itself(metric, self.x_axis)
        if self.x_axis and self.several:
            msg = "A bar chart of several metrics has a group for each: leave its x axis blank"
            raise ValueError(msg)
        return self

    @property
    def several(self) -> bool:
        """Whether it may draw more than one metric: it names several, or a pattern."""
        return len(self.metrics) > 1 or bool(KeyPatterns(tuple(self.metrics)).wildcards)

    @property
    def title(self) -> str:
        """What it draws, as its title says it."""
        return f"{self.aggregation}({', '.join(self.metrics)})"


def _sorted_groups(
    grouped: pd.DataFrame, x_col: str, x_axis_type: typing.Literal["auto", "number", "category", "date"]
) -> pd.DataFrame:
    match x_axis_type:
        case "category":
            return grouped.sort_values(x_col, key=lambda s: s.astype(str))
        case "date":
            return grouped.sort_values(x_col)
        case "number":
            return grouped.iloc[pd.to_numeric(grouped[x_col], errors="coerce").argsort()]
        case "auto":
            numeric_x = pd.to_numeric(grouped[x_col], errors="coerce")
            if numeric_x.notna().all():
                return grouped.iloc[numeric_x.argsort()]
            return grouped.sort_values(x_col, key=lambda s: s.astype(str))


def _per_run_values(
    dataframe: pd.DataFrame, column: str, by: str | None, aggregation: Aggregation
) -> pd.DataFrame:
    """A row per run, and per value of `by` if given: `column` aggregated over its rows there (last, for "latest"), as `_VALUE`."""
    keys = [by] if by else list[str]()
    if aggregation == "latest":
        rows = latest_per_run(dataframe, [*keys, column])
    else:
        # `by` is the run itself when the bars are the runs.
        rows = (
            dataframe.dropna(subset=[*keys, column])
            .groupby(list(dict.fromkeys(["run_id", *keys])), as_index=False, sort=False)[[column]]
            .agg(aggregation)
        )
    return rows.rename(columns={column: _VALUE})


def _metric_labels(asked: list[str], keys: list[str]) -> list[str]:
    """
    What the group of each metric of `keys` is called: its key, or what the wildcards of the one pattern asked stood for.

    `test/f1/*` names `test/f1/cat` "cat"; two metrics it would call alike are called by their keys.
    """
    patterns = KeyPatterns(tuple(asked))
    if len(asked) == 1 and patterns.wildcards:
        captured = ["/".join(patterns.capture(key) or (key,)) for key in keys]
        if len(set(captured)) == len(captured):
            return captured
    return keys


def _bars(
    dataframe: pd.DataFrame, parameters: BarChartSettings, metrics: list[str], x_col: str | None
) -> pd.DataFrame:
    """A row per run and group: its bar there (`_VALUE`), in the group (`_GROUP`) of its `x_col` value, or of its metric."""
    if x_col is not None:
        (metric,) = metrics
        rows = _per_run_values(dataframe, metric, x_col, parameters.aggregation)
        return rows.assign(**{_GROUP: rows[x_col]})
    labels = _metric_labels(parameters.metrics, metrics)
    return pd.concat(
        [
            _per_run_values(dataframe, metric, None, parameters.aggregation).assign(**{_GROUP: label})
            for metric, label in zip(metrics, labels, strict=True)
        ],
        ignore_index=True,
    )


def _groups(bars: pd.DataFrame, parameters: BarChartSettings) -> pd.DataFrame:
    """A row per group (as `parameters` sort them), in `_GROUP`, and a column per run: its bar there, empty if it has none."""
    # `pivot` sorts its rows; the order they were first seen in is what a sort of "none" keeps.
    wide = (
        bars.pivot(index=_GROUP, columns="run_id", values=_VALUE)
        .reindex(bars[_GROUP].unique())
        .rename_axis(columns=None)
        .reset_index()
    )
    if parameters.sort != "none":
        wide = _sorted_groups(wide, _GROUP, parameters.x_axis_type)
        if parameters.sort == "descending":
            wide = wide.iloc[::-1]
    return wide


def _is_named_run_axis(x_col: str, dataframe: pd.DataFrame) -> bool:
    """Whether the groups are the runs, which `dataframe` has the names of."""
    return x_col == MetricColumn.RUN_ID and RUN_NAME_COLUMN in dataframe.columns


def _run_labels(run_ids: pd.Series[typing.Any], dataframe: pd.DataFrame) -> list[str]:
    """Each of `run_ids` by its name in `dataframe` (else "Run <id>"), by name and id where two share a name."""
    names: dict[str, typing.Any] = {}
    if RUN_NAME_COLUMN in dataframe.columns:
        named = dataframe.drop_duplicates(MetricColumn.RUN_ID)
        # By text, since a chart whose x-axis type is "category" has its ids as text.
        names = dict(zip(named[MetricColumn.RUN_ID].astype(str), named[RUN_NAME_COLUMN], strict=True))
    labels = [
        name if isinstance(name := names.get(str(run_id)), str) and name else f"Run {run_id}"
        for run_id in run_ids
    ]
    taken = Counter(labels)
    return [
        f"{label} ({run_id})" if taken[label] > 1 else label
        for label, run_id in zip(labels, run_ids, strict=True)
    ]


def _coerce_x_axis(dataframe: pd.DataFrame, x_col: str, x_axis_type: str) -> None:
    """
    Read the x-axis column as the type the chart was set to, in place: `dataframe` is the chart's own copy.

    A value a forced type cannot read is left empty, never kept as it was: a group's bars are drawn only where the axis
    can place them, rather than as text sorted among the dates or numbers.
    """
    match x_axis_type:
        case "date":
            dataframe[x_col] = pd.to_datetime(dataframe[x_col], utc=True, errors="coerce", format="ISO8601")
        case "number":
            dataframe[x_col] = pd.to_numeric(dataframe[x_col], errors="coerce")
        case "category":
            dataframe[x_col] = dataframe[x_col].astype(str)
        case "auto":
            if str(dataframe[x_col].dtype) in ("object", "str"):
                with contextlib.suppress(ValueError, TypeError):
                    dataframe[x_col] = pd.to_datetime(dataframe[x_col], utc=True, format="ISO8601")


class BarChart(ChartType[BarChartSettings, pd.DataFrame, dmc.Stack], frozen=True, extra="forbid"):
    """A bar chart comparing an aggregated metric across groups of a metric or hyperparameter."""

    name: typing.ClassVar[str] = "bar"

    @typing.override
    @classmethod
    def parameter_type(cls) -> type[BarChartSettings]:
        return BarChartSettings

    @classmethod
    @typing.override
    def render(cls, parameters: BarChartSettings, dataframe: pd.DataFrame) -> dmc.Stack:
        # `dataframe` is the caller's (a chart's own frame, but a test or a plugin may share one): mutating it in
        # place (the coercion loop below does) would corrupt it for whatever reads it next.
        drawn = ", ".join(parameters.metrics)
        if dataframe.empty:
            return nothing_logged(drawn)
        dataframe = dataframe.copy()
        metrics = metric_columns(dataframe, parameters.metrics)
        if not metrics:
            return nothing_logged(drawn)
        x_col = frame_column(dataframe, parameters.x_axis) if parameters.x_axis else None

        for metric in metrics:
            if str(dataframe[metric].dtype) in ("object", "str"):
                with contextlib.suppress(ValueError, TypeError):
                    dataframe[metric] = pd.to_datetime(dataframe[metric], utc=True, format="ISO8601")

        if x_col is not None:
            _coerce_x_axis(dataframe, x_col, parameters.x_axis_type)
            if (
                dataframe[x_col].isna().all()
            ):  # rows, but no x the axis can place (no date, for a date axis): say so
                return nothing_to_place(drawn, x_col)

        # Every run is its own bar in each group it has a value in (#493) -- two runs that end on one learning rate, or
        # share a hidden size, sit side by side in its group, rather than being merged into one bar or hidden by it.
        bars = _bars(dataframe, parameters, metrics, x_col)
        if bars.empty:
            return nothing_logged(drawn)
        wide = _groups(bars, parameters)
        run_ids: list[typing.Any] = [run_id for run_id in wide.columns if run_id != _GROUP]
        by_run_name = x_col is not None and _is_named_run_axis(x_col, dataframe)
        # A group that is a run is told by its name, not its id.
        ticks = _run_labels(wide[_GROUP], dataframe) if by_run_name else wide[_GROUP].tolist()
        # Groups of metrics are what the one pattern names, or the metrics.
        x_title = "run" if by_run_name else parameters.x_axis or (drawn if parameters.several else "metric")
        tick_key = parameters.x_axis or _METRIC_TICK

        # Carried on each row (not a real plotted column) so the tooltip's labelFormatter --
        # `bar_chart_tooltip.js` -- can prefix the hovered x-value with what it actually is,
        # e.g. "hidden_size: 128" instead of a bare "128".
        data = [
            {
                tick_key: tick,
                "__x_axis_name__": x_title,
                **{str(run_id): value for run_id, value in values.items() if pd.notna(value)},
            }
            for tick, values in zip(ticks, wide[run_ids].to_dict(orient="records"), strict=True)
        ]
        # A group holding one run's bar (every one of them, when the groups are the runs) is stacked so that the bar
        # fills it, where side by side it would sit in a slot of its own, among slots left empty by the other runs.
        shares_a_group = bool((wide[run_ids].notna().sum(axis=1) > 1).any())
        series = [
            {"name": str(run_id), "label": label, "color": series_color(int(run_id))}
            for run_id, label in zip(run_ids, _run_labels(pd.Series(run_ids), dataframe), strict=True)
        ]

        # Recharts' `layout` (what mantine's `orientation` controls) decides which axis is the
        # category axis -- x for the default `horizontal` orientation, y for `vertical` -- so the
        # `type: "category"` override and the axis labels have to follow it too, or the flipped
        # chart ends up with a numeric category axis and swapped labels.
        value_label = (
            f"{parameters.aggregation}("
            f"{fit_axis_label(drawn, parameters.max_axis_label_chars - len(parameters.aggregation) - 2)})"
        )
        x_axis_props: dict[str, typing.Any] = (
            {"type": "category"} if parameters.orientation == "horizontal" else {}
        )
        y_axis_props: dict[str, typing.Any] = (
            {"type": "category"}
            if parameters.orientation == "vertical"
            else {"width": VALUE_AXIS_WIDTH, "tickFormatter": {"function": "barChartValueTick"}}
        )
        x_axis_label = (
            fit_axis_label(x_title, parameters.max_axis_label_chars)
            if parameters.orientation == "horizontal"
            else value_label
        )

        plot = dmc.BarChart(
            h=parameters.height,
            data=data,  # pyrefly: ignore [bad-argument-type]
            dataKey=tick_key,
            series=series,  # pyrefly: ignore [bad-argument-type]
            type="default" if shares_a_group else "stacked",
            orientation=parameters.orientation,
            xAxisLabel=x_axis_label,
            xAxisProps=x_axis_props,
            yAxisProps=y_axis_props,
            **runs_legend(parameters.legend),
            withXAxis=True,
            withYAxis=True,
            tickLine="xy",
            # See `line_chart.py`'s matching `lineProps` -- Recharts otherwise replays a `<Bar>`'s
            # enter animation on every data-prop change, not just the first render, which reads as
            # the whole chart flashing on each live-update poll rather than just its values moving.
            barProps={"isAnimationActive": False},
            # Placed as every chart places its tooltip (`TOOLTIP_PROPS`, `_chart_tooltip.py`).
            # labelFormatter prefixes the hovered x-value with the axis name -- see
            # `__x_axis_name__` above and `bar_chart_tooltip.js` (registered by `plug`, below).
            tooltipProps={
                **TOOLTIP_PROPS,
                "labelFormatter": {"function": "barChartTooltipLabel"},
            },
            # syncMethod="value" matches synced charts (e.g. accuracy-by-hidden-size next to
            # loss-by-hidden-size) by x-axis value rather than array index, so their tooltips
            # line up even if one chart is missing a group the other has.
            #
            # Recharts' default margins are too tight for the ticks at the edges, which crowd the plot area
            # (and the next chart over, once several sit side by side); give every edge breathing room.
            barChartProps={
                "syncId": tick_key,
                "syncMethod": "value",
                "margin": {"left": 10, "right": 20, "top": 10, "bottom": 10},
            },
        )
        return titled(parameters.title, plot)

    @classmethod
    @typing.override
    def data_request(cls, parameters: BarChartSettings) -> DataRequest:
        # A bar of a run's latest value is taken from the run's series itself, so it needs no more; any other
        # aggregation is of the steps a run logged in a group, so the chart reads them all, as a line chart does.
        # x_axis may be a metric or a hyperparameter -- which, the data says when it comes back, so it is asked for as
        # both; asking for a key that isn't a real hyperparameter reads nothing. A pattern is read as every metric it names.
        reduction = MetricReduction.LATEST if parameters.aggregation == "latest" else MetricReduction.HISTORY
        metrics = KeyPatterns(tuple(parameters.metrics))
        x_axis = frozenset({parameters.x_axis} if parameters.x_axis else ())
        return DataRequest(
            metrics=metrics.exact | x_axis,
            metric_patterns=metrics.wildcards,
            reductions=MetricReductions(default=reduction),
            hparams=x_axis,
        )

    @classmethod
    @typing.override
    def natural_width(cls, parameters: BarChartSettings) -> int:
        return parameters.width or round(parameters.height * 16 / 9)

    @classmethod
    @typing.override
    def field_column_kinds(cls) -> dict[str, ColumnKind]:
        return {"metrics": ColumnKind.METRIC, "x_axis": ColumnKind.GROUPING}


def plug(app: Dash) -> None:
    """
    Plugin.

    Registers this chart type, plus the `labelFormatter` its tooltip needs (see `render` and
    `bar_chart_tooltip.js`), served from this app instance only via `serve_asset`.
    """
    BarChart.register(allow_override=True)
    serve_asset(app, AssetKind.SCRIPT, _TOOLTIP_JS_PATH.name, _TOOLTIP_JS_PATH.read_bytes())
    serve_chart_tooltip(app)
