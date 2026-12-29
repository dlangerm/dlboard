"""
A line chart's runs grouped by a hyperparameter's value: a mean line per value, in a band from its lowest run to its highest.

Deliberately narrow (#699): one key, its values compared as they read, at most `max_groups` groups, over the runs the panel
already draws -- a pandas reduction of the chart's own frame, with no read of its own. Each run counts at every x
within the range it logged over, by its nearest logged value there (`nearest_filled`), so runs
that logged at different steps still share a mean. Drawn with Plotly (`_themed_figure`), since Mantine's line chart
draws no band; a group's color comes from its value, the same on every chart and page, unless another value on the chart
takes it first (`group_slots`).
"""

from __future__ import annotations

import typing
import zlib

import numpy as np
import pandas as pd

from dlboard.models import MetricColumn, RunId, hparam_column
from dlboard.serve import SeriesDash, series_color, series_dash
from dlboard.serve._series import SERIES_SLOTS

_NONE: typing.Final = "(none)"
"""The group of the runs that were not given the hyperparameter."""
_BAND_OPACITY: typing.Final = 0.15


def groups_of(dataframe: pd.DataFrame, key: str) -> dict[RunId, str]:
    """Each run's group: its value of hyperparameter `key`, as it reads, or `_NONE`."""
    column = hparam_column(key)
    runs = dataframe.drop_duplicates(MetricColumn.RUN_ID)
    values = runs[column] if column in runs.columns else pd.Series(None, index=runs.index, dtype=object)
    return {
        RunId(int(run)): _NONE if pd.isna(value) else str(value)
        for run, value in zip(runs[MetricColumn.RUN_ID], values, strict=True)
    }


def group_slots(groups: list[str]) -> dict[str, int]:
    """
    Each group's series slot (`series_color`, then `series_dash`), no two alike, in the order given.

    A group's own color is its value's hash's, so it is the same wherever the value is drawn; one an earlier group on
    the chart has taken (two hashes can share a color: there are only `SERIES_SLOTS`) moves on to the next color free,
    and with every color taken the colors come round again dashed.
    """
    taken: dict[str, int] = {}
    for group in groups:
        own = zlib.crc32(group.encode()) % SERIES_SLOTS
        free = (
            slot
            for dash in range(len(SeriesDash))
            for color in range(SERIES_SLOTS)
            if (slot := dash * SERIES_SLOTS + (own + color) % SERIES_SLOTS) not in taken.values()
        )
        taken[group] = next(free)
    return taken


def nearest_filled(points: pd.DataFrame, x_axis: str, line: str, value: str) -> pd.DataFrame:
    """
    `points` (a row each: its `x_axis`, which `line` it is on, its `value`) as a row per x, and a column per line.

    Runs routinely log at different x's, so each line has its *nearest* value at every x any of them has, the
    earlier of two as near: its group's mean is then of the same runs all the way along. Filling stops at a
    line's own first and last x: a run that stopped early would else count at its final value out to the
    longest run's last step.
    """
    every, first, row = np.unique(_axis_positions(points[x_axis]), return_index=True, return_inverse=True)
    column, lines = pd.factorize(points[line], sort=True)
    shape, last = (len(every), len(lines)), len(every) - 1
    values = np.full(shape, np.nan)
    values[row, column] = points[value]
    # The row of the point each line has at or before every x, and at or after it: -1 and past the last, where
    # it has none.
    before, after = np.full(shape, -1), np.full(shape, last + 1)
    before[row, column] = after[row, column] = row
    before = np.maximum.accumulate(before)
    after = np.minimum.accumulate(after[::-1])[::-1]
    in_range: np.ndarray = (before >= 0) & (after <= last)
    before, after = before.clip(min=0), after.clip(max=last)
    at = every[:, np.newaxis]
    after_is_nearer: np.ndarray = every[after] - at < at - every[before]
    nearest = np.where(after_is_nearer, after, before)
    filled = np.where(in_range, np.take_along_axis(values, nearest, axis=0), np.nan)
    return pd.DataFrame(filled, columns=lines.astype(str)).assign(
        **{x_axis: points[x_axis].iloc[first].reset_index(drop=True)}
    )


def _axis_positions(x: pd.Series) -> np.ndarray:
    """Where each x sits on the axis, as numbers to measure distances with: a time as its integer ticks."""
    return x.to_numpy(dtype="int64" if pd.api.types.is_datetime64_any_dtype(x) else float)


class RunValues(typing.NamedTuple):
    """Each run's values at every x its group is drawn at (`nearest_filled`, all of the same runs and x's)."""

    lowest: pd.DataFrame
    average: pd.DataFrame
    highest: pd.DataFrame


def grouped_traces(
    values: RunValues, x_axis: str, groups: dict[RunId, str], key: str, max_groups: int
) -> tuple[list[dict[str, typing.Any]], int]:
    """
    Plotly traces of each group's band and mean over its runs' `values`, and how many groups were left out.

    Groups are drawn in the order of their values, the first `max_groups` of them.
    """
    members: dict[str, list[str]] = {}
    for run, group in groups.items():
        if str(run) in values.average.columns:
            members.setdefault(group, []).append(str(run))
    drawn = sorted(members)[:max_groups]
    x = values.average[x_axis].tolist()
    traces: list[dict[str, typing.Any]] = []
    for group, slot in group_slots(drawn).items():
        runs = members[group]
        color = series_color(slot)
        hidden = {"type": "scatter", "mode": "lines", "x": x, "line": {"width": 0}, "hoverinfo": "skip"}
        shared = {"legendgroup": group, "showlegend": False}
        name = f"{key}={group} ({len(runs)} runs)"
        traces += [
            hidden | shared | {"y": values.highest[runs].max(axis=1).tolist()},
            hidden
            | shared
            | {
                "y": values.lowest[runs].min(axis=1).tolist(),
                "fill": "tonexty",
                "fillcolor": f"{color}/{_BAND_OPACITY}",
            },
            {
                "type": "scatter",
                "mode": "lines",
                "x": x,
                "y": values.average[runs].mean(axis=1).tolist(),
                "name": name,
                "legendgroup": group,
                "line": {"color": color, "width": 2, "dash": series_dash(slot).plotly},
                # A row of the hover card at the cursor's x (`x unified`), which names the x once above them all.
                "hovertemplate": f"<b>%{{y:.4~g}}</b>  {key}={group}<extra></extra>",
            },
        ]
    return traces, len(members) - len(drawn)
