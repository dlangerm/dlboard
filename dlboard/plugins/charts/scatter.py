"""
A metric against a hyperparameter (or another metric), a point per run: which setting of a sweep moved the metric.

Each run is one point, at the latest value it logged of each axis (`models.MetricReduction.LATEST`): what it reads grows with
the runs the panel draws, never with how long they trained. Drawn with Plotly, in the runs' own colors
(`_themed_figure`), so a point is the color of the run's line in every other chart.
"""

from __future__ import annotations

import typing

import dash_mantine_components as dmc
import pandas as pd
from pydantic import BaseModel, Field

from dlboard import models
from dlboard.plugins.charts import _themed_figure
from dlboard.plugins.charts._chart_title import titled
from dlboard.plugins.charts._empty_chart import nothing_logged
from dlboard.plugins.charts._grouping import frame_column, latest_per_run, run_names
from dlboard.plugins.charts._legend import Legend
from dlboard.serve import series_color

if typing.TYPE_CHECKING:
    from dash import Dash

_KIND: typing.Final = "scatter"
_RING: typing.Final = "var(--mantine-color-body)"

Scale = typing.Literal["linear", "log"]
"""How an axis spaces its values: evenly, or by order of magnitude."""


class ScatterSettings(BaseModel, frozen=True, extra="forbid", use_attribute_docstrings=True):
    """Scatter settings."""

    x: str
    """A hyperparameter (`lr`) or a metric, each run's latest value of it."""
    y: str
    """A metric (or a hyperparameter), each run's latest value of it."""
    x_scale: typing.Annotated[Scale, models.DISPLAY_SECTION] = Field(default="linear")
    """"log" for a learning rate or a weight decay, spread over orders of magnitude."""
    y_scale: typing.Annotated[Scale, models.DISPLAY_SECTION] = Field(default="linear")
    """"log" for a loss spread over orders of magnitude."""
    legend: typing.Annotated[Legend, models.DISPLAY_SECTION] = Legend.AUTO
    """"auto" draws no legend of the runs: the run table keys each run by its color, and hovering a point names it."""
    height: typing.Annotated[int, models.DISPLAY_SECTION] = Field(default=360)
    width: typing.Annotated[int | None, models.DISPLAY_SECTION] = Field(default=None)
    """Overall chart width in px. Leave blank to size it automatically from height."""


def _axis(title: str, scale: Scale, values: pd.Series) -> dict[str, typing.Any]:
    """
    An axis of `values`, titled: a log one over a decade or more is named at its powers of ten alone.

    Plotly's own log ticks name every digit between them too, a crowd of numbers under a sweep's few points.
    """
    axis: dict[str, typing.Any] = {"title": {"text": title}, "type": scale}
    positive = pd.to_numeric(values, errors="coerce").where(lambda value: value > 0).dropna()
    if scale == "log" and len(positive) and positive.max() >= 10 * positive.min():
        axis |= {
            "dtick": 1,
            "minor": {"dtick": "D1", "ticks": "outside", "ticklen": 3, "tickcolor": _themed_figure.BORDER},
        }
    return axis


class ScatterChart(models.ChartType[ScatterSettings, pd.DataFrame, dmc.Stack], frozen=True, extra="forbid"):
    """A point per run: its latest value of `y` against its `x`, a hyperparameter or a metric."""

    name: typing.ClassVar[str] = "scatter"

    @typing.override
    @classmethod
    def parameter_type(cls) -> type[ScatterSettings]:
        return ScatterSettings

    @typing.override
    @classmethod
    def render(cls, parameters: ScatterSettings, dataframe: pd.DataFrame) -> dmc.Stack:
        return cls.render_in(parameters, dataframe, models.RenderContext())

    @typing.override
    @classmethod
    def render_in(
        cls, parameters: ScatterSettings, dataframe: pd.DataFrame, context: models.RenderContext
    ) -> dmc.Stack:
        title = f"{parameters.y} by {parameters.x}"
        x, y = frame_column(dataframe, parameters.x), frame_column(dataframe, parameters.y)
        if dataframe.empty or x not in dataframe.columns or y not in dataframe.columns:
            return dmc.Stack([nothing_logged(title)])
        per_run = latest_per_run(dataframe, [x, y])
        if per_run.empty:
            return dmc.Stack([nothing_logged(title)])
        runs = [models.RunId(int(run)) for run in per_run[models.MetricColumn.RUN_ID]]
        names = run_names(dataframe)
        # A trace per run, so its hover card names it; no legend, as the side panel lists the runs in their colors.
        traces = [
            {
                "type": "scatter",
                "mode": "markers",
                "name": names.get(run, f"Run {run}"),
                "x": [at_x],
                "y": [at_y],
                # Ringed in the page's own color, so points that overlap stay two.
                "marker": {"color": series_color(run), "size": 11, "line": {"color": _RING, "width": 2}},
                "hovertemplate": f"<b>%{{fullData.name}}</b><br>{parameters.y}: %{{y}}<br>{parameters.x}: %{{x}}<extra></extra>",
            }
            for run, at_x, at_y in zip(runs, per_run[x], per_run[y], strict=True)
        ]
        layout = _themed_figure.plotly_layout(
            xaxis=_axis(parameters.x, parameters.x_scale, per_run[x]),
            yaxis=_axis(parameters.y, parameters.y_scale, per_run[y]),
            hovermode="closest",
            showlegend=parameters.legend.drawn(needed=False),
        )
        drawn = dataframe[models.MetricColumn.RUN_ID].nunique()
        notes = (
            [dmc.Text(f"{len(runs)} of the {drawn} runs shown logged both", size="xs", c="dimmed")]
            if len(runs) < drawn
            else list[dmc.Text]()
        )
        graph = _themed_figure.themed_graph(
            _KIND,
            (context.chart_id, parameters),
            {"data": traces, "layout": layout},
            _themed_figure.chart_height(parameters.height),
        )
        return titled(title, graph, *notes)

    @typing.override
    @classmethod
    def data_request(cls, parameters: ScatterSettings) -> models.DataRequest:
        # Either axis may be a hyperparameter or a metric, which the data says when it comes back: it is asked for as
        # both, and a key that is no hyperparameter reads nothing. A metric is read at its latest value alone.
        keys = frozenset({parameters.x, parameters.y})
        return models.DataRequest(
            metrics=keys,
            reductions=models.MetricReductions(default=models.MetricReduction.LATEST),
            hparams=keys,
        )

    @typing.override
    @classmethod
    def natural_width(cls, parameters: ScatterSettings) -> int:
        return parameters.width or round(parameters.height * 4 / 3)

    @typing.override
    @classmethod
    def field_column_kinds(cls) -> dict[str, models.ColumnKind]:
        return {"x": models.ColumnKind.GROUPING, "y": models.ColumnKind.GROUPING}


def plug(app: Dash) -> None:
    """Plugin: registers this chart type, and the browser-side step that draws its figures in the theme."""
    ScatterChart.register(allow_override=True)
    _themed_figure.register_themed_graphs(app, _KIND)
