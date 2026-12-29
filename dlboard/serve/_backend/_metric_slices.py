"""
What the database sends back of a long series cut into slices of its steps (`MetricReduction.SLICED`), as rows to draw.

The slices are the same for every run of a metric. The database reduces each slice of a series on its own;
what needs the ones before it, a series smoothed along its whole length, is carried from slice to slice here.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Final, NamedTuple

import numpy as np
import pandas as pd

from dlboard import models
from dlboard.serve._backend._metric_frame import MetricRow

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence

    from dlboard.serve._backend._sql import AnyRow

NEGLIGIBLE: Final = 1e-20
"""
A value that weighs less than this in an average is left out of it: far below what a float of the average
holds.
"""


class Slices(NamedTuple):
    """Slices of steps, end to end: each `stride` steps wide, the first starting at `origin`."""

    origin: int
    stride: int

    @classmethod
    def over(cls, ends: Collection[tuple[int, int]], most: int) -> Slices:
        """
        At most `most` slices over the steps from the first to the last of `ends` (each a series' first step and last).

        Each spans a power of two steps, two or more, and starts at a multiple of it, so they stay put as a
        run trains until they double. (Steps on both sides of 0 are never in one slice, so those are two at
        the least.)
        """
        first, last = min(start for start, _ in ends), max(end for _, end in ends)
        stride = 2
        while last // stride - first // stride >= max(most, 2 if first < 0 <= last else 1):
            stride *= 2
        return cls(first // stride * stride, stride)


class SliceRow(NamedTuple):
    """One slice of one series, as the database reduces it; a sum for each average read follows."""

    key: str
    run_id: models.RunId
    at: int
    """Which slice, from 0."""
    low: float
    high: float
    since: str
    """When its first value was logged, as stored (`MetricRow.timestamp_utc`)."""
    until: str
    count: int


def reach(smoothing: float) -> int:
    """How many of the latest values a series smoothed with this weight is made of, to all the precision it has."""
    return math.ceil(math.log(NEGLIGIBLE) / math.log(smoothing))


def _smoothed(
    at: np.ndarray, series: np.ndarray, count: np.ndarray, weighed: np.ndarray, smoothing: np.ndarray
) -> np.ndarray:
    """
    Each series smoothed as it stands at the end of each of its slices: `ewm(adjust=True)` of its values.

    A slice is number `at` of the series numbered `series`, which is smoothed with the weight `smoothing`.
    `weighed` is the average's sum over its `count` values alone, the last weighed most. The sum up to a
    slice's end is that and the sum up to the slice before it, faded by as many values as this one has.
    """
    known, series = np.unique(series, return_inverse=True)
    # A step logged since the slices were cut can be in one before the first.
    at = at - at.min()
    shape = (int(at.max()) + 1, len(known))
    counts, total, weight = np.zeros(shape), np.zeros(shape), np.zeros(len(known))
    counts[at, series], total[at, series], weight[series] = count, weighed, smoothing
    fade: np.ndarray = np.power(weight, counts)
    # Each sum is first of its own slice, then of twice as many up to it every time round, until it is of them
    # all.
    summed = 1
    while summed < len(total):
        total[summed:] += fade[summed:] * total[:-summed]
        fade[summed:] *= fade[:-summed]
        summed *= 2
    # What the weights of a series' values up to there add up to. Before its first they are nothing, and never
    # read.
    return total[at, series] / (1 - fade[at, series])


def sliced_rows(
    rows: Iterable[AnyRow],
    smoothings: Mapping[str, Sequence[float]],
    slices: Mapping[str, Slices],
    ends: Mapping[tuple[models.RunId, str], tuple[int, int]],
) -> pd.DataFrame:
    """
    The `MetricRow`s of what the database sent back of the `slices` of each key.

    That is a `SliceRow` each, then a sum for each of the `smoothings` of its key (and 0 for as many more as
    another has).

    Two a slice, at its first step and its last, within the steps its series logged (`ends`, by run and key):
    so no slice says it holds steps past them. A slice of what a run logged since its `ends` were read is past
    them whole, and is at the step of it that is nearest: always two rows, neither another slice's.
    """
    sums = [f"sum {n}" for n in range(max(len(weights) for weights in smoothings.values()))]
    frame = pd.DataFrame(rows, columns=[*SliceRow._fields, *sums])
    if frame.empty:
        return pd.DataFrame(columns=list(MetricRow._fields))
    at = frame["at"].to_numpy(dtype="int64")
    series, known = pd.factorize(pd.MultiIndex.from_frame(frame[["run_id", "key"]]))
    logged = np.array([ends[one] for one in known])[series]
    cut = np.array([slices[key] for _, key in known])[series]
    starts: np.ndarray = cut[:, 0] + at * cut[:, 1]
    ends_at: np.ndarray = starts + cut[:, 1] - 1
    first = np.clip(logged[:, 0], starts, ends_at)
    last = np.clip(logged[:, 1], first, ends_at)

    def rows(step: np.ndarray, key: pd.Series, value: pd.Series | np.ndarray, when: str) -> pd.DataFrame:
        columns = (frame["run_id"], step, key, value, frame[when])
        return pd.DataFrame(dict(zip(MetricRow._fields, columns, strict=True)))

    names = {key: models.slice_low_column(key) for key in frame["key"].unique()}
    parts = [
        rows(first, frame["key"].map(names), frame["low"], "since"),
        rows(last, frame["key"], frame["high"], "until"),
    ]
    count = frame["count"].to_numpy(dtype="float64")
    for n, column in enumerate(sums):
        asked = {key: weights[n] for key, weights in smoothings.items() if n < len(weights)}
        smoothing = frame["key"].map(asked).to_numpy(dtype="float64")
        average = frame[column].to_numpy(dtype="float64") / count
        smoothed = smoothing > 0
        if smoothed.any():
            weighed = frame.loc[smoothed, column].to_numpy(dtype="float64")
            average[smoothed] = _smoothed(
                at[smoothed], series[smoothed], count[smoothed], weighed, smoothing[smoothed]
            )
        averages = {key: models.slice_average_column(key, weight) for key, weight in asked.items()}
        # A key with fewer averages has none here: its rows are of no column.
        parts.append(rows(last, frame["key"].map(averages), average, "until").dropna(subset="key"))
    return pd.concat(parts, ignore_index=True)
