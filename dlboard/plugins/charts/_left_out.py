"""What a chart says of the runs it leaves out, when they logged more together than it can read."""

from __future__ import annotations

import typing

import dash_mantine_components as dmc

from dlboard import models
from dlboard.serve import tooltip

if typing.TYPE_CHECKING:
    from collections.abc import Collection

    import pandas as pd
    from dash import html

_NAMED: typing.Final = 8
"""How many of the runs it leaves out a chart names."""


def left_out_note(
    dataframe: pd.DataFrame, left_out: Collection[tuple[int, str]], drawn: int, *, several: bool
) -> list[html.Span]:
    """
    A note that names the runs `left_out`, each with a metric of its own to draw, beside the `drawn` lines; none if none.

    `several` is whether the chart draws several metrics, and so more lines than runs.
    """
    if not left_out:
        return []
    runs = sorted({run_id for run_id, _ in left_out}, reverse=True)
    names = dict[int, str]()
    if models.RUN_NAME_COLUMN in dataframe:
        known = dataframe.dropna(subset=[models.RUN_NAME_COLUMN]).drop_duplicates("run_id")
        names |= zip(known["run_id"], known[models.RUN_NAME_COLUMN], strict=True)
    named = ", ".join(names.get(run_id, f"Run {run_id}") for run_id in runs[:_NAMED])
    more = f" and {len(runs) - _NAMED} more" if len(runs) > _NAMED else ""
    text = (
        f"{len(left_out):,} of {len(left_out) + drawn:,} {'lines' if several else 'runs'} not drawn: "
        "too many values to read at once"
    )
    why = (
        "Together these runs logged more values than one chart reads, so the newest are drawn, each from every value "
        f"it logged. Show fewer runs to see the others: {named}{more}"
    )
    return [tooltip(dmc.Text(text, size="xs", c="orange"), label=why, multiline=True, width=320)]
