"""
What the database sends back of a long series cut into slices of its steps (`MetricReduction.SLICED`), as rows to draw.

The slices are the same for every series read together. The database reduces each slice of a series on its own; what
needs the ones before it, a series smoothed along its whole length, is carried from slice to slice here.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, Final, NamedTuple

import numpy as np
import pandas as pd

from dlboard import models
from dlboard.serve._backend._metric_frame import MetricRow

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

NEGLIGIBLE: Final = 1e-20
"""A value that weighs less than this in an average is left out of it: far below what a float of the average holds."""


class Slices(NamedTuple):
    """Slices of steps, end to end: each `stride` steps wide, the first starting at `origin`."""

    origin: int
    stride: int

    @classmethod
    def over(cls, ends: Iterable[tuple[int, int]], most: int) -> Slices:
        """
        At most `most` slices over the steps from the first to the last of `ends` (each a series' first step and last).

        Each spans a power of two steps, two or more, and starts at a multiple of it, so they stay put as a run trains
        until they double. (Steps on both sides of 0 are never in one slice, so those are two at the least.)
        """
        ends = list(ends)
        first, last = min(start for start, _ in ends), max(end for _, end in ends)
        stride = 2
        while last // stride - first // stride >= max(most, 2 if first < 0 <= last else 1):
            stride *= 2
        return cls(first // stride * stride, stride)


class SliceRow(NamedTuple):
    """One slice of one series, as the database reduces it; its averages follow, a column for each smoothing read."""

    key: str
    run_id: int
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


def _smoothed(slices: pd.DataFrame, weighed: pd.Series, smoothing: float) -> np.ndarray:
    """
    Each series smoothed with this weight as it stands at the end of each of its `slices`: `ewm(adjust=True)` of its values.

    `weighed` is the average's sum over the slice alone, its last value weighed most. The sum up to a slice's end is that
    and the sum up to the slice before it, faded by as many values as this one has; so is the weight it is divided by.
    """
    series, _ = pd.factorize(pd.MultiIndex.from_frame(slices[["key", "run_id"]]))
    at = slices["at"].to_numpy(dtype="int64")
    shape = (int(at.max()) + 1, int(series.max()) + 1)
    counts, sums = np.zeros(shape), np.zeros(shape)
    counts[at, series], sums[at, series] = slices["count"], weighed
    fades = np.power(smoothing, counts)
    total: np.ndarray = np.zeros(shape[1])
    weight: np.ndarray = np.zeros(shape[1])
    smoothed = np.empty(shape)
    # A slice before its series starts is nothing over nothing, and never read.
    with np.errstate(invalid="ignore"):
        for index in range(shape[0]):
            total = total * fades[index] + sums[index]
            weight = weight * fades[index] + (1 - fades[index])
            smoothed[index] = total / weight
    return smoothed[at, series]


def sliced_rows(
    rows: Sequence[Sequence[Any]],
    smoothings: Sequence[float],
    slices: Slices,
    ends: Mapping[tuple[int, str], tuple[int, int]],
) -> pd.DataFrame:
    """
    The `MetricRow`s of what the database sent back of `slices` (a `SliceRow` each, then an average for each smoothing).

    Two a slice, at its first step and its last, within the steps its series logged (`ends`, by run and key): so no slice
    says it holds steps past them.
    """
    averages = [f"average {smoothing}" for smoothing in smoothings]
    frame = pd.DataFrame(list(rows), columns=[*SliceRow._fields, *averages])
    if frame.empty:
        return pd.DataFrame(columns=list(MetricRow._fields))
    logged = np.array([ends[series] for series in zip(frame["run_id"], frame["key"], strict=True)])
    starts = slices.origin + frame["at"].to_numpy(dtype="int64") * slices.stride
    first = np.maximum(starts, logged[:, 0])
    last = np.minimum(starts + slices.stride - 1, logged[:, 1])

    def of(step: np.ndarray, key: pd.Series, value: pd.Series | np.ndarray, when: str) -> pd.DataFrame:
        columns = (frame["run_id"], step, key, value, frame[when])
        return pd.DataFrame(dict(zip(MetricRow._fields, columns, strict=True)))

    names = {key: models.slice_low_column(key) for key in frame["key"].unique()}
    parts = [
        of(first, frame["key"].map(names), frame["low"], "since"),
        of(last, frame["key"], frame["high"], "until"),
    ]
    for smoothing, column in zip(smoothings, averages, strict=True):
        names = {key: models.slice_average_column(key, smoothing) for key in names}
        average = _smoothed(frame, frame[column], smoothing) if smoothing else frame[column]
        parts.append(of(last, frame["key"].map(names), average, "until"))
    return pd.concat(parts, ignore_index=True)
