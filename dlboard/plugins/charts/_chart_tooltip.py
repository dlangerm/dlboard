"""
The hover tooltip every Recharts chart (the line chart, the bar chart) places the same way, kept inside the window.

It sits `TOOLTIP_OFFSET` pixels off the hovered point, so it does not cover the spot being read, and may leave its own
chart to do so (`allowEscapeViewBox`): on a short chart, a tooltip kept inside it would cover most of the plot whatever
its offset. Painted above the chart beside it, which it can now reach into, rather than under it.

Free of its chart, Recharts never turns it to the cursor's other side, so near the window's right edge it would be drawn
past it. `_chart_tooltip.js` turns it there, or lifts it off the bottom, once Recharts has placed it.
"""

from __future__ import annotations

import typing
from pathlib import Path
from weakref import WeakSet

from dlboard.serve import AssetKind, serve_asset

if typing.TYPE_CHECKING:
    from dash import Dash

TOOLTIP_OFFSET: typing.Final = 30
"""How far, in pixels, a tooltip is drawn from the point it describes."""

TOOLTIP_PROPS: typing.Final = {
    "offset": TOOLTIP_OFFSET,
    "allowEscapeViewBox": {"x": True, "y": True},
    "wrapperStyle": {"zIndex": 100},
}
"""Where a chart's `tooltipProps` place its tooltip; a chart adds what it draws in it."""

_SCRIPT: typing.Final = Path(__file__).with_name("_chart_tooltip.js")
_STYLES: typing.Final = Path(__file__).with_name("_chart_tooltip.css")
_served: WeakSet[Dash] = WeakSet()


def serve_chart_tooltip(app: Dash) -> None:
    """
    Serve every chart's tooltip card (its styles) and the script that keeps it in the window, once for `app`.

    Whichever chart asks first: the line chart's and the series band's tooltips are the same card.
    """
    if app in _served:
        return
    _served.add(app)
    serve_asset(app, AssetKind.SCRIPT, _SCRIPT.name, _SCRIPT.read_bytes())
    serve_asset(app, AssetKind.STYLESHEET, _STYLES.name, _STYLES.read_bytes())
