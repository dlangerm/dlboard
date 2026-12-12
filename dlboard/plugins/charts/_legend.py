"""
Whether a chart draws its legend, a setting of each chart that has one.

The run table beside the charts keys every run by its color (a dot before its name), so a legend of the runs repeats it
and takes the plot's height: by default a chart draws its legend only where it names what the run table can't.
"""

from __future__ import annotations

import typing
from enum import StrEnum
from typing import Final


class Legend(StrEnum):
    """When a chart draws its legend."""

    AUTO = "auto"
    """Only where it names what the run table can't: a chart's groups, or which run each of a histogram's rows is."""

    SHOWN = "shown"
    HIDDEN = "hidden"

    def drawn(self, *, needed: bool) -> bool:
        """Whether the legend is drawn, on a chart whose legend is `needed` to read it (`AUTO` draws it then alone)."""
        match self:
            case Legend.AUTO:
                return needed
            case Legend.SHOWN:
                return True
            case Legend.HIDDEN:
                return False


LEGEND_MAX_HEIGHT: Final = 64
"""The most of a chart's height, in px, its legend takes: two rows of it, scrolling past them, so the plot keeps its own."""


def runs_legend(legend: Legend) -> dict[str, typing.Any]:
    """
    A Mantine chart's legend of its runs, as `legend` says: the run table keys them, so `AUTO` leaves it out.

    Held to `LEGEND_MAX_HEIGHT` and scrolled past it, since Recharts takes a legend's rows from the plot.
    """
    return {
        "withLegend": legend.drawn(needed=False),
        "legendProps": {"wrapperStyle": {"maxHeight": LEGEND_MAX_HEIGHT, "overflowY": "auto"}},
    }
