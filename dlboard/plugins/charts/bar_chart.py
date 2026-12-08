"""A bar chart that compares an aggregated metric across groups (e.g. accuracy by hidden size), a bar for each run in each group."""

from __future__ import annotations

import contextlib
import html
import typing
from collections import Counter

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
    MetricColumn,
    MetricReduction,
    MetricReductions,
    RenderContext,
)
from dlboard.plugins.charts._axis_label import DEFAULT_MAX_AXIS_LABEL_CHARS, MaxAxisLabelChars, fit_axis_label
from dlboard.plugins.charts._chart_title import titled
from dlboard.plugins.charts._empty_chart import nothing_logged, nothing_to_place
from dlboard.plugins.charts._grouping import frame_column, latest_per_run
from dlboard.plugins.charts._themed_figure import (
    graph_instance,
    plotly_layout,
    register_themed_graphs,
    themed_graph,
)
from dlboard.plugins.charts.line_chart import LEGEND, VALUE_TICKS, not_against_itself
from dlboard.serve import series_color

if typing.TYPE_CHECKING:
    from dash import Dash

_KIND: typing.Final = "bar"
"""The kind of a bar chart's graph (`themed_graph`)."""
_GROUP: typing.Final = "__group__"
"""The column of the x values the bars are grouped by, whatever they are the values of."""


class BarChartSettings(BaseModel, frozen=True, extra="forbid", use_attribute_docstrings=True):
    """Bar chart settings."""

    column: str
    """The metric to aggregate onto each bar."""
    x_axis: typing.Annotated[str, LAYERED]
    """The metric or hyperparameter key to group bars by, e.g. "hidden_size": a group for each value, with a bar in it for each run that has it."""
    aggregation: typing.Literal["latest", "mean", "median", "min", "max", "sum", "count"] = Field(
        default="latest"
    )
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
    height: typing.Annotated[int, DISPLAY_SECTION] = 300
    width: typing.Annotated[int | None, DISPLAY_SECTION] = Field(default=None)
    """Overall chart width in px. Leave blank to size it automatically from height."""
    max_axis_label_chars: typing.Annotated[
        MaxAxisLabelChars, DISPLAY_SECTION, Field(title="Max axis label characters")
    ] = DEFAULT_MAX_AXIS_LABEL_CHARS
    """Longest axis title, in characters. A longer metric name is shortened to its last characters behind an ellipsis, so it stays inside the chart; raise it for a taller or wider chart."""
    legend: typing.Annotated[bool, DISPLAY_SECTION] = False
    """A legend of the runs under the plot. Off, hovering a group names each bar's run, and the run table shows each in its color; bars that are the runs never have one."""

    @model_validator(mode="after")
    def _distinct_axes(self) -> typing.Self:
        not_against_itself(self.column, self.x_axis)
        return self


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


def _per_run_values(dataframe: pd.DataFrame, x_col: str, parameters: BarChartSettings) -> pd.DataFrame:
    """A row per run and x value: the column aggregated over the run's rows at that value, or its last of it, for "latest"."""
    if parameters.aggregation == "latest":
        return latest_per_run(dataframe, [x_col, parameters.column])
    rows = dataframe.dropna(subset=[x_col, parameters.column])
    # `x_col` is the run itself when the bars are the runs.
    keys = list(dict.fromkeys(["run_id", x_col]))
    return rows.groupby(keys, as_index=False, sort=False)[[parameters.column]].agg(parameters.aggregation)


def _groups(per_run: pd.DataFrame, x_col: str, parameters: BarChartSettings) -> pd.DataFrame:
    """A row per x value (as `parameters` sort them), in `_GROUP`, and a column per run: its bar there, empty if it has none."""
    groups = per_run.assign(**{_GROUP: per_run[x_col]})
    # `pivot` sorts its rows; the order they were first seen in is what a sort of "none" keeps.
    wide = (
        groups.pivot(index=_GROUP, columns="run_id", values=parameters.column)
        .reindex(groups[_GROUP].unique())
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


def _drawn(parameters: BarChartSettings, dataframe: pd.DataFrame, chart_id: str) -> dmc.Stack:
    """A bar per run in each group it has a value in, with Plotly: hovering a group lists each of its runs' bars."""
    # `dataframe` is the caller's (a chart's own frame, but a test or a plugin may share one): mutating it in
    # place (the coercion loop below does) would corrupt it for whatever reads it next.
    if dataframe.empty:
        return nothing_logged(parameters.column)
    dataframe = dataframe.copy()
    x_col = frame_column(dataframe, parameters.x_axis)

    if str(dataframe[parameters.column].dtype) in ("object", "str"):
        with contextlib.suppress(ValueError, TypeError):
            dataframe[parameters.column] = pd.to_datetime(
                dataframe[parameters.column], utc=True, format="ISO8601"
            )

    _coerce_x_axis(dataframe, x_col, parameters.x_axis_type)
    if dataframe[x_col].isna().all():  # rows, but no x the axis can place (no date, for a date axis): say so
        return nothing_to_place(parameters.column, x_col)

    # Every run is its own bar in each group it has a value in (#493) -- two runs that end on one learning rate, or
    # share a hidden size, sit side by side in its group, rather than being merged into one bar or hidden by it.
    per_run = _per_run_values(dataframe, x_col, parameters)
    if per_run.empty:
        return nothing_logged(parameters.column)
    wide = _groups(per_run, x_col, parameters)
    run_ids: list[int | str] = [run_id for run_id in wide.columns if run_id != _GROUP]
    by_run_name = _is_named_run_axis(x_col, dataframe)
    # A group that is a run is told by its name, not its id.
    ticks = pd.Series(_run_labels(wide[_GROUP], dataframe) if by_run_name else wide[_GROUP], index=wide.index)
    x_title = "run" if by_run_name else parameters.x_axis

    # "horizontal" (the default) stands the bars up over groups along the x axis; "vertical" lays them along the y.
    upright = parameters.orientation == "horizontal"
    groups, values = ("x", "y") if upright else ("y", "x")
    traces = [
        {
            "type": "bar",
            "name": label,
            "orientation": "v" if upright else "h",
            # Only the run's own bars: an empty one is still a shape for Plotly to draw.
            groups: ticks[wide[run_id].notna()].tolist(),
            values: wide[run_id].dropna().tolist(),
            "marker": {"color": series_color(int(run_id))},
            "hovertemplate": f"{html.escape(label)}: %{{{values}:.5~g}}<extra></extra>",
        }
        for run_id, label in zip(run_ids, _run_labels(pd.Series(run_ids), dataframe), strict=True)
    ]
    value_title = (
        f"{parameters.aggregation}("
        f"{fit_axis_label(parameters.column, parameters.max_axis_label_chars - len(parameters.aggregation) - 2)})"
    )
    group_axis = {
        "type": "category",
        "showgrid": False,  # a line between groups says nothing a gap does not
        # In the order the groups were sorted in, not the order the runs' bars first name them.
        "categoryorder": "array",
        "categoryarray": ticks.tolist(),
        "unifiedhovertitle": {"text": f"{html.escape(x_title)}: %{{{groups}}}"},
        **(
            {"title": {"text": fit_axis_label(x_title, parameters.max_axis_label_chars)}}
            if upright
            # Read from the top down, as the groups were sorted, where Plotly would start a y axis at its foot.
            else {"autorange": "reversed"}
        ),
    }
    value_axis = {"tickformat": VALUE_TICKS, **({} if upright else {"title": {"text": value_title}})}
    instance = graph_instance(chart_id, parameters)
    layout = plotly_layout(
        parameters.height,
        xaxis=group_axis if upright else value_axis,
        yaxis=value_axis if upright else group_axis,
        # A group holding one run's bar (every one of them, when the groups are the runs) is stacked so that the bar
        # fills it, where side by side it would sit in a slot of its own, among slots left empty by the other runs.
        barmode="group" if bool((wide[run_ids].notna().sum(axis=1) > 1).any()) else "stack",
        hovermode=f"{groups} unified",
        # Groups that are the runs name each bar's run: there is nothing for a legend to add.
        showlegend=parameters.legend and not by_run_name,
        legend=LEGEND,
        uirevision=instance,
    )
    graph = themed_graph(_KIND, instance, {"data": traces, "layout": layout}, parameters.height)
    return titled(f"{parameters.aggregation}({parameters.column})", graph)


class BarChart(ChartType[BarChartSettings, pd.DataFrame, dmc.Stack], frozen=True, extra="forbid"):
    """A bar chart comparing an aggregated metric across groups of a metric or hyperparameter."""

    name: typing.ClassVar[str] = "bar"

    @typing.override
    @classmethod
    def parameter_type(cls) -> type[BarChartSettings]:
        return BarChartSettings

    @classmethod
    @typing.override
    def render_in(
        cls, parameters: BarChartSettings, dataframe: pd.DataFrame, context: RenderContext
    ) -> dmc.Stack:
        return _drawn(parameters, dataframe, context.chart_id)

    @classmethod
    @typing.override
    def render(cls, parameters: BarChartSettings, dataframe: pd.DataFrame) -> dmc.Stack:
        return _drawn(parameters, dataframe, "")

    @classmethod
    @typing.override
    def data_request(cls, parameters: BarChartSettings) -> DataRequest:
        # A bar of a run's latest value is taken from the run's series itself, so it needs no more; any other
        # aggregation is of the steps a run logged in a group, so the chart reads them all, as a line chart does.
        # x_axis may be a metric or a hyperparameter -- which, the data says when it comes back, so it is asked for as
        # both; asking for a key that isn't a real hyperparameter reads nothing.
        reduction = MetricReduction.LATEST if parameters.aggregation == "latest" else MetricReduction.HISTORY
        return DataRequest(
            metrics=frozenset({parameters.column, parameters.x_axis}),
            reductions=MetricReductions(default=reduction),
            hparams=frozenset({parameters.x_axis}),
        )

    @classmethod
    @typing.override
    def natural_width(cls, parameters: BarChartSettings) -> int:
        return parameters.width or round(parameters.height * 16 / 9)

    @classmethod
    @typing.override
    def field_column_kinds(cls) -> dict[str, ColumnKind]:
        return {"column": ColumnKind.METRIC, "x_axis": ColumnKind.GROUPING}


def plug(app: Dash) -> None:
    """
    Plugin.

    Registers this chart type and its graphs' theming.
    """
    BarChart.register(allow_override=True)
    register_themed_graphs(app, _KIND)
