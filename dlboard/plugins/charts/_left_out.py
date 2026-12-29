"""What a chart leaves out when its runs logged more than it can read or show, and what it says of that."""

from __future__ import annotations

import typing

import dash_mantine_components as dmc

from dlboard import models
from dlboard.plugins.charts._grouping import run_names
from dlboard.serve import tooltip

if typing.TYPE_CHECKING:
    from collections.abc import Collection

    import pandas as pd
    from dash import html

_NAMED: typing.Final = 8
"""How many of the runs it leaves out a chart names."""


def _names(dataframe: pd.DataFrame, run_ids: Collection[models.RunId]) -> str:
    """The newest of `run_ids` by name, and how many more there are."""
    names = run_names(dataframe)
    named = ", ".join(names.get(run_id, f"Run {run_id}") for run_id in sorted(run_ids, reverse=True)[:_NAMED])
    return f"{named} and {len(run_ids) - _NAMED} more" if len(run_ids) > _NAMED else named


def _note(text: str, why: str) -> html.Span:
    return tooltip(dmc.Text(text, size="xs", c="orange"), label=why, multiline=True, width=320)


def unread_runs(dataframe: pd.DataFrame, metric: str, x_col: str | None) -> set[models.RunId]:
    """The runs with a value of `metric` to draw, had it been read, or what it is drawn against been (`left_out_column`)."""

    def runs_with(*columns: str) -> set[models.RunId]:
        present = [column for column in columns if column in dataframe.columns]
        return set[models.RunId](
            dataframe.loc[dataframe[present].notna().any(axis=1), models.MetricColumn.RUN_ID]
        )

    unread = models.left_out_column(metric)
    if x_col is None or x_col in models.MetricColumn:
        return runs_with(unread)
    x_unread = models.left_out_column(x_col)
    return runs_with(unread, x_unread) & runs_with(metric, unread) & runs_with(x_col, x_unread)


def left_out_note(
    dataframe: pd.DataFrame,
    left_out: Collection[tuple[models.RunId, str]],
    drawn: int,
    *,
    unit: typing.Literal["runs", "lines", "bars"] = "runs",
) -> list[html.Span]:
    """
    A note that names the runs `left_out`, each with a metric of its own to draw, beside the `drawn` ones; none if none.

    `unit` is what a run and a metric are one of: a run, unless the chart draws several metrics of each.
    """
    if not left_out:
        return []
    return [
        _note(
            f"{len(left_out):,} of {len(left_out) + drawn:,} {unit} not drawn: too many values to read at once",
            "Together these runs logged more values than one chart reads, so the newest are drawn, each from every value "
            f"it logged. Show fewer runs to see the others: {_names(dataframe, {run_id for run_id, _ in left_out})}",
        )
    ]


def newest_that_fit(runs: pd.Series[int], limit: int) -> pd.Series[bool]:
    """
    Which of a chart's rows or bars to show, given the run of each: those of the newest runs that have `limit` or fewer together.

    A run is shown whole or not at all, but for the newest: if it alone has more than `limit`, its last ones are shown.
    """
    held = runs.value_counts().sort_index(ascending=False)
    fitting = held.index[held.cumsum() <= limit]
    if len(fitting):
        return runs.isin(fitting)
    newest = runs == runs.max()
    return newest & (newest.to_numpy()[::-1].cumsum()[::-1] <= limit)


def cut_note(
    dataframe: pd.DataFrame,
    runs: pd.Series[int],
    shown: pd.Series[bool],
    *,
    unit: typing.Literal["rows", "bars", "files"],
    setting: str,
) -> list[html.Span]:
    """A note of how many of a chart's rows, bars or files are `shown`, given the run of each, naming the runs that have none; none if all are."""
    if shown.all():
        return []
    whole = {models.RunId(run) for run in set(runs) - set(runs[shown])}
    others = f"Show fewer runs to see the others: {_names(dataframe, whole)}. " if whole else ""
    of_these = f"Sorting and filtering are of these {unit} alone. " if unit != "bars" else ""
    return [
        _note(
            f"{shown.sum():,} of {len(shown):,} {unit} shown",
            f"These are the {'newest runs that fit' if whole else f'last {unit}'}. {others}{of_these}"
            f"{setting} sets how many {unit} a chart shows.",
        )
    ]
