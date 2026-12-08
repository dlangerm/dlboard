"""
A Plotly figure drawn in the page's theme: the line, bar, series band, scatter and parallel coordinates charts'.

Plotly drops a color it can't parse, and a theme's colors are CSS variables (`series_color`), so the graph starts
empty and its figure waits in a store: `themed_figure.js` hands Plotly the figure with the theme's colors put in place of
them, when it arrives, and again whenever the color scheme changes.
"""

from __future__ import annotations

import hashlib
import json
import typing
from pathlib import Path

from dash import MATCH, Input, Output, dcc, html

from dlboard.plugins.charts._plotly_colors import serve_plotly_colors
from dlboard.serve import ClientsideScript

if typing.TYPE_CHECKING:
    from dash import Dash
    from pydantic import BaseModel

_JS: typing.Final = ClientsideScript(Path(__file__).with_name("themed_figure.js"))

Figure = dict[str, typing.Any]
"""A Plotly figure as JSON, its colors named as theme variables (`var(--dl-series-3)`) wherever it likes."""


_CONFIG: typing.Final[dcc.Graph.Config] = {
    "displayModeBar": "hover",
    "displaylogo": False,
    "modeBarButtonsToRemove": ["select2d", "lasso2d", "autoScale2d", "sendChartToCloud"],
    "responsive": True,
}
"""
Zoom (drag a range, double-click to reset), pan and save as PNG, in a bar over the chart's corner while it is hovered.

A selection is left out: nothing on the page acts on one.
So is sharing, which uploads the chart to Plotly Cloud: what a dlboard holds stays on its own server.
"""


def graph_instance(chart_id: str, parameters: BaseModel) -> str:
    """A graph's instance, one per chart and settings: the editor's preview of a chart must not share its ids."""
    raw = json.dumps([chart_id, parameters.model_dump()], sort_keys=True)
    return hashlib.shake_256(raw.encode()).hexdigest(8)


def themed_graph(kind: str, instance: str, figure: Figure, height: int) -> html.Div:
    """A graph of `kind` (a chart type's own) drawing `figure` in the theme; register `kind` with `register_themed_graphs`."""
    return html.Div(
        [
            dcc.Store(id={"type": f"{kind}-figure", "instance": instance}, data=figure),
            dcc.Graph(
                id={"type": f"{kind}-graph", "instance": instance},
                figure={"data": [], "layout": {"height": height}},
                config=_CONFIG,
                style={"height": f"{height}px", "width": "100%"},
            ),
        ]
    )


def register_themed_graphs(app: Dash, kind: str) -> None:
    """Draw every `themed_graph` of `kind` in the theme: from its chart type's `plug`, once."""
    serve_plotly_colors(app)
    app.clientside_callback(
        _JS.source,
        Output({"type": f"{kind}-graph", "instance": MATCH}, "figure"),
        Input({"type": f"{kind}-figure", "instance": MATCH}, "data"),
    )


def plotly_layout(
    height: int,
    xaxis: Figure | None = None,
    yaxis: Figure | None = None,
    **layout: typing.Any,  # noqa: ANN401 -- Plotly's own layout JSON
) -> Figure:
    """A layout in the page's colors on a clear background, as every themed chart has; each axis and `layout` add to it."""
    text, grid = "var(--mantine-color-text)", "var(--mantine-color-default-border)"
    axis = {"gridcolor": grid, "linecolor": grid, "zeroline": False, "automargin": True}
    return {
        "height": height,
        "margin": {"l": 10, "r": 10, "t": 10, "b": 10},
        "font": {"color": text},
        "xaxis": axis | (xaxis or {}),
        "yaxis": axis | (yaxis or {}),
        "paper_bgcolor": "rgba(0,0,0,0)",
        "plot_bgcolor": "rgba(0,0,0,0)",
        **layout,
    }
