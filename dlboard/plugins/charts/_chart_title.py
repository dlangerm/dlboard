"""The heading a metric chart carries above its plot."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import dash_mantine_components as dmc

if TYPE_CHECKING:
    from dash.development.base_component import Component

AXIS_TITLE_OVERHANG: Final = 16
"""How far in px a line or bar chart's x-axis title is drawn below the chart, at most: a note under it keeps clear of it."""


def titled(title: str, plot: Component, *below: Component) -> dmc.Stack:
    """
    `plot` under `title`, in full, and anything said about it `below`.

    A plot's own axis titles are shortened to fit it (see `fit_axis_label`), so a long metric name
    could not otherwise be read whole.
    """
    return dmc.Stack(
        [dmc.Text(title, fw=700, size="sm", style={"overflowWrap": "anywhere"}), plot, *below], gap="xs"
    )
