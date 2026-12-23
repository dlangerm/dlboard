"""
A Plotly figure drawn in the page's theme: every first-party Plotly chart's (series band, scatter, histogram, ...).

Plotly drops a color it can't parse, and a theme's colors are CSS variables (`series_color`), so the graph starts
empty and its figure waits in a store: `themed_figure.js` hands Plotly the figure with the theme's colors put in place of
them, when it arrives, and again whenever the color scheme changes.

`THEME` is the template each is drawn with, so a Plotly chart reads as the Mantine charts beside it do: their font,
their axes and a hover card like their tooltip.
"""

from __future__ import annotations

import typing
from pathlib import Path

from dash import MATCH, Input, Output, dcc, html

from dlboard.plugins.charts._instance import chart_instance
from dlboard.plugins.charts._legend import LEGEND_MAX_HEIGHT
from dlboard.plugins.charts._plotly_colors import serve_plotly_colors
from dlboard.serve import ClientsideScript, series_color
from dlboard.serve._series import SERIES_SLOTS

if typing.TYPE_CHECKING:
    from dash import Dash
    from pydantic import BaseModel

_JS: typing.Final = ClientsideScript(Path(__file__).with_name("themed_figure.js"))

Figure = dict[str, typing.Any]
"""A Plotly figure as JSON, its colors named as theme variables (`var(--dl-series-3)`) wherever it likes."""

TEXT: typing.Final = "var(--mantine-color-text)"
BORDER: typing.Final = "var(--mantine-color-default-border)"
FONT: typing.Final = {"color": TEXT, "family": "var(--mantine-font-family)", "size": 12}
TICKS: typing.Final = {"color": "var(--mantine-color-dimmed)", "size": 12}
"""What an axis says (its ticks, its title), dimmed under the values it is the scale of."""
SEQUENTIAL: typing.Final = [[0, "var(--dl-sequential-low)"], [1, "var(--dl-sequential-high)"]]
"""A Plotly colorscale of the theme's one hue, from least to most: the least recedes into the page, in either scheme."""
_CLEAR: typing.Final = "rgba(0,0,0,0)"
_AXIS: typing.Final = {
    "zeroline": False,
    "gridcolor": BORDER,
    "griddash": "dash",
    "linecolor": BORDER,
    "zerolinecolor": BORDER,
    "tickcolor": BORDER,
    "tickfont": TICKS,
    "title": {"font": TICKS, "standoff": 8},
    "automargin": True,
}

THEME: typing.Final = {
    "layout": {
        "font": FONT,
        "paper_bgcolor": _CLEAR,
        "plot_bgcolor": _CLEAR,
        "colorway": [series_color(slot) for slot in range(SERIES_SLOTS)],
        # As Mantine's charts draw theirs (`line_chart.py`): a line and ticks along the bottom, dashed rows up.
        "xaxis": _AXIS
        | {
            "showgrid": False,
            "showline": True,
            "ticks": "outside",
            # The line a hover over every series at once (`x unified`) draws at the cursor, as Recharts' cursor is.
            "spikecolor": "var(--mantine-color-dimmed)",
            "spikethickness": 1,
            "spikedash": "solid",
        },
        "yaxis": _AXIS | {"nticks": 6},  # about as many as Recharts draws
        "legend": {"bgcolor": _CLEAR, "font": FONT},
        # The card every chart's tooltip is (`_chart_tooltip.css`), as near as Plotly's own hover label comes to it.
        "hoverlabel": {
            "bgcolor": "var(--mantine-color-body)",
            "bordercolor": BORDER,
            "font": FONT,
            "align": "left",
        },
    }
}
"""
The Plotly template a first-party Plotly chart is drawn with: the page's colors, font, axes and hover card.

A template only supplies defaults, so whatever a figure sets itself (a trace's color, an axis title) is kept. Its
colors are CSS variables, which Plotly cannot read: the browser resolves them (`plotly_colors.js`).
"""


EMPTY_FIGURE: typing.Final[Figure] = {
    "data": [],
    "layout": {
        "paper_bgcolor": _CLEAR,
        "plot_bgcolor": _CLEAR,
        "xaxis": {"visible": False},
        "yaxis": {"visible": False},
    },
}
"""What a graph shows until its figure comes: nothing. Plotly's own empty graph is a white one with axes, a flash on a dark page."""


def chart_height(height: int) -> str:
    """
    A chart's `height` setting as the CSS length it is drawn at: shorter on a compact page.

    The page's density (`_density.py`) sets `--dl-chart-scale` (`_shell.css`), so a chart need not know it, and a chart
    saved at 300 px is drawn at 200 on a compact page and 300 on a comfortable one.
    """
    return f"calc({height}px * var(--dl-chart-scale, 1))"


def themed_graph(kind: str, chart: tuple[str, BaseModel], figure: Figure, height: str) -> html.Div:
    """
    A graph of `kind` (a chart type's own) drawing `figure` in the theme; register `kind` with `register_themed_graphs`.

    It is `height` tall (a CSS length, as `chart_height` gives), and the figure fills it: a figure's own height is not
    drawn (`dcc.Graph`'s `responsive`).

    Its ids are one per `chart`, its id and settings (`chart_instance`).
    """
    chart_id, parameters = chart
    instance = chart_instance(chart_id, parameters)
    return html.Div(
        [
            dcc.Store(id={"type": f"{kind}-figure", "instance": instance}, data=figure),
            dcc.Graph(
                id={"type": f"{kind}-graph", "instance": instance},
                figure=EMPTY_FIGURE,
                # A WebGL trace (parallel coordinates') picks the line under the cursor on a canvas of 1 pixel a pixel:
                # at Plotly's 2 it reads the wrong pixel, and no line is ever under the cursor.
                config={"displayModeBar": False, "responsive": True, "plotGlPixelRatio": 1},
                style={"height": height, "width": "100%"},
            ),
        ],
        # Held from the start: a graph takes no room at all until Plotly itself has loaded.
        style={"height": height},
    )


def register_themed_graphs(app: Dash, kind: str) -> None:
    """Draw every `themed_graph` of `kind` in the theme: from its chart type's `plug`, once."""
    serve_plotly_colors(app)
    app.clientside_callback(
        _JS.source,
        Output({"type": f"{kind}-graph", "instance": MATCH}, "figure"),
        Input({"type": f"{kind}-figure", "instance": MATCH}, "data"),
    )


def plotly_layout(**layout: typing.Any) -> Figure:  # noqa: ANN401 -- Plotly's own layout JSON
    """
    A layout in `THEME`, its legend above the plot to the right; `layout` adds to it.

    A chart says whether it is drawn (`showlegend`, from its `Legend` setting); held to `LEGEND_MAX_HEIGHT`, a legend of
    many leaves the plot its height. The figure fills its graph (`themed_graph`), so it sets no height of its own.
    """
    return {
        "template": THEME,
        "margin": {"l": 10, "r": 20, "t": 10, "b": 10},
        "legend": {
            "orientation": "h",
            "x": 1,
            "xanchor": "right",
            "y": 1,
            "yanchor": "bottom",
            "maxheight": LEGEND_MAX_HEIGHT,
        },
        **layout,
    }
