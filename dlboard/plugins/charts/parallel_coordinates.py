"""
A sweep's hyperparameters and where each run ended up, side by side: an axis per hyperparameter and one for the metric.

A line per run crosses each axis at its value, coloured by its latest value of the metric, so the settings of the runs
that did best line up. Brushing an axis (dragging along it) keeps the lines through that range, in Plotly itself, on
what the browser already holds. What it reads is a row per run (`models.MetricReduction.LATEST`, and each run's
hyperparameters): it grows with the runs the panel draws, never with how long they trained.
"""

from __future__ import annotations

import typing
from pathlib import Path

import dash_mantine_components as dmc
import pandas as pd
from dash import html
from pydantic import BaseModel, Field

from dlboard import models
from dlboard.plugins.charts import _themed_figure
from dlboard.plugins.charts._chart_title import titled
from dlboard.plugins.charts._chart_tooltip import TOOLTIP_OFFSET, serve_chart_tooltip
from dlboard.plugins.charts._empty_chart import nothing_logged
from dlboard.plugins.charts._grouping import frame_column, run_names
from dlboard.serve import AssetKind, series_color, serve_asset

if typing.TYPE_CHECKING:
    from dash import Dash

_KIND: typing.Final = "parallel-coordinates"
_MISSING: typing.Final = "(none)"
"""A run's value of a hyperparameter it was not given, on a categorical axis."""
_SCRIPT: typing.Final = Path(__file__).with_name("parallel_coordinates_tooltip.js")


class _LineRun(BaseModel, frozen=True, extra="forbid"):
    """The run a line is of, as its hover card names it."""

    name: str
    color: str
    """Its color in every other chart (`series_color`): its line here is the metric's."""
    value: float
    """Its latest value of the metric."""


class ParallelCoordinatesHover(BaseModel, frozen=True, extra="forbid"):
    """What `parallel_coordinates_tooltip.js` says of the line under the cursor: whose it is, and its metric."""

    metric: str
    offset: int = TOOLTIP_OFFSET
    runs: list[_LineRun]
    """A line's run, at the line's index (Plotly's `curveNumber` for it)."""


class ParallelCoordinatesSettings(BaseModel, frozen=True, extra="forbid", use_attribute_docstrings=True):
    """Parallel coordinates settings."""

    metric: str
    """The metric each run's line is coloured by, and the last axis: its latest value."""
    hparams: list[str] = Field(default_factory=list[str])
    """The hyperparameters to give an axis each, in order. Leave empty for every one the runs shown do not all share."""
    max_axes: typing.Annotated[int, models.ADVANCED_SECTION] = Field(default=12, ge=1, le=32)
    """The most hyperparameter axes drawn: past a dozen the lines are too close to follow."""
    height: typing.Annotated[int, models.DISPLAY_SECTION] = Field(default=420)
    width: typing.Annotated[int, models.DISPLAY_SECTION] = Field(default=960)
    """Overall chart width in px."""


def per_run(dataframe: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    """A row per run: the latest value it logged of each of `columns` (empty where it has none)."""
    ordered = (
        dataframe.sort_values(models.MetricColumn.STEP)
        if models.MetricColumn.STEP in dataframe.columns
        else dataframe
    )
    return ordered.groupby(models.MetricColumn.RUN_ID)[columns].last().reset_index()


def _dimension(label: str, values: pd.Series) -> dict[str, typing.Any]:
    """An axis: numbers where every value is one, else the values as categories, in order."""
    numeric = pd.to_numeric(values, errors="coerce")
    if numeric.notna().all():
        return {"label": label, "values": numeric.tolist()}
    shown = [_MISSING if pd.isna(value) else str(value) for value in values.tolist()]
    categories = sorted(set(shown))
    return {
        "label": label,
        "values": [categories.index(value) for value in shown],
        "tickvals": list(range(len(categories))),
        "ticktext": categories,
    }


def chosen_axes(parameters: ParallelCoordinatesSettings, runs: pd.DataFrame) -> tuple[list[str], int]:
    """The hyperparameters given an axis, by key, and how many more differ than `max_axes` lets on."""
    if parameters.hparams:
        named = [key for key in parameters.hparams if models.hparam_column(key) in runs.columns]
        return named[: parameters.max_axes], max(0, len(named) - parameters.max_axes)
    differing = sorted(
        column.removeprefix(models.HPARAM_COLUMN_PREFIX)
        for column in runs.columns
        if column.startswith(models.HPARAM_COLUMN_PREFIX) and runs[column].astype(str).nunique() > 1
    )
    return differing[: parameters.max_axes], max(0, len(differing) - parameters.max_axes)


class ParallelCoordinatesChart(
    models.ChartType[ParallelCoordinatesSettings, pd.DataFrame, dmc.Stack], frozen=True, extra="forbid"
):
    """An axis per hyperparameter and one for the metric, a line per run through its values, coloured by the metric."""

    name: typing.ClassVar[str] = "parallel_coordinates"

    @typing.override
    @classmethod
    def parameter_type(cls) -> type[ParallelCoordinatesSettings]:
        return ParallelCoordinatesSettings

    @typing.override
    @classmethod
    def render(cls, parameters: ParallelCoordinatesSettings, dataframe: pd.DataFrame) -> dmc.Stack:
        return cls.render_in(parameters, dataframe, models.RenderContext())

    @typing.override
    @classmethod
    def render_in(
        cls, parameters: ParallelCoordinatesSettings, dataframe: pd.DataFrame, context: models.RenderContext
    ) -> dmc.Stack:
        metric = frame_column(dataframe, parameters.metric)
        if dataframe.empty or metric not in dataframe.columns:
            return dmc.Stack([nothing_logged(parameters.metric)])
        columns = [metric, *(c for c in dataframe.columns if c.startswith(models.HPARAM_COLUMN_PREFIX))]
        runs = per_run(dataframe, columns).dropna(subset=[metric])
        axes, more = chosen_axes(parameters, runs)
        if runs.empty or not axes:
            text = "The runs shown share every hyperparameter" if not runs.empty else None
            return dmc.Stack([dmc.Text(text, c="dimmed")] if text else [nothing_logged(parameters.metric)])
        # Plotly halos a parallel axis's numbers in its guess at the background, a smudge on the page's own.
        ticks = _themed_figure.TICKS | {"shadow": "none"}
        trace = {
            "type": "parcoords",
            "dimensions": [
                *(_dimension(key, runs[models.hparam_column(key)]) for key in axes),
                {"label": parameters.metric, "values": runs[metric].tolist()},
            ],
            "line": {
                "color": runs[metric].tolist(),
                "colorscale": _themed_figure.SEQUENTIAL,
                "showscale": True,
                "colorbar": {
                    "title": {"text": parameters.metric, "font": _themed_figure.TICKS},
                    "tickfont": _themed_figure.TICKS,
                    "thickness": 10,
                    "outlinewidth": 0,
                },
            },
            "labelfont": _themed_figure.FONT | {"shadow": "none"},
            "tickfont": ticks,
            "rangefont": ticks,
        }
        names = run_names(dataframe)
        # Its lines are the metric's colors, not the runs': its hover card names the run of the line under the cursor.
        hover = ParallelCoordinatesHover(
            metric=parameters.metric,
            runs=[
                _LineRun(
                    name=names.get(models.RunId(int(run)), f"Run {run}"),
                    color=series_color(int(run)),
                    value=value,
                )
                for run, value in zip(runs[models.MetricColumn.RUN_ID], runs[metric], strict=True)
            ],
        )
        layout = _themed_figure.plotly_layout(
            margin={"l": 50, "r": 50, "t": 50, "b": 20}, meta=hover.model_dump(mode="json")
        )
        notes = [
            dmc.Text(f"{len(runs)} runs drawn: the panel's", size="xs", c="dimmed"),
            *(
                [
                    dmc.Text(
                        f"{more} more hyperparameters differ: name the ones to draw in `hparams`",
                        size="xs",
                        c="dimmed",
                    )
                ]
                if more
                else []
            ),
        ]
        graph = _themed_figure.themed_graph(
            _KIND,
            (context.chart_id, parameters),
            {"data": [trace], "layout": layout},
            _themed_figure.chart_height(parameters.height),
        )
        return titled(
            f"{parameters.metric} by hyperparameter",
            html.Div(graph, className="dl-parallel-coordinates"),
            *notes,
        )

    @typing.override
    @classmethod
    def data_request(cls, parameters: ParallelCoordinatesSettings) -> models.DataRequest:
        # A row per run: the metric's latest value, and the hyperparameters named (every one, to find those that differ).
        return models.DataRequest(
            metrics=frozenset({parameters.metric}),
            reductions=models.MetricReductions(default=models.MetricReduction.LATEST),
            hparams=frozenset(parameters.hparams),
            hparam_patterns=frozenset[str]() if parameters.hparams else models.EVERY_KEY,
        )

    @typing.override
    @classmethod
    def natural_width(cls, parameters: ParallelCoordinatesSettings) -> int:
        return parameters.width

    @typing.override
    @classmethod
    def field_column_kinds(cls) -> dict[str, models.ColumnKind]:
        return {"metric": models.ColumnKind.METRIC, "hparams": models.ColumnKind.HPARAM}


def plug(app: Dash) -> None:
    """Plugin: registers this chart type, the browser-side step that draws its figures in the theme, and its hover card."""
    ParallelCoordinatesChart.register(allow_override=True)
    _themed_figure.register_themed_graphs(app, _KIND)
    serve_chart_tooltip(app)
    serve_asset(app, AssetKind.SCRIPT, _SCRIPT.name, _SCRIPT.read_bytes())
