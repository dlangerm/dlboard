"""
`SampleSummary`: the distribution of the many samples of a metric that one logged value stands for.

A run samples its system metrics every second or so and logs a value every few minutes, their mean. This goes
beside it, so that the spike and the stall the mean hides are still there to draw, at a size that does not
depend on how often it sampled.
"""

from __future__ import annotations

import typing
from typing import TYPE_CHECKING, Final

import numpy as np
import numpy.typing as npt
from pydantic import BaseModel, Field, model_validator

if TYPE_CHECKING:
    from collections.abc import Sequence

MAX_CLUSTERS: Final = 16
"""
The most clusters a summary made here keeps.

On simulated GPU, memory, power and CPU readings, 16 put every percentile of a five-minute window within some
5% of the window's range, and 1% typically; two hours of windows together, within 0.5%. What a table's row
costs besides (its key, its indexes) is twice what they do, so fewer would save little.
"""

_ACCEPTED_CLUSTERS: Final = 256
"""The most a summary may have to be stored: room for a client that keeps more than `MAX_CLUSTERS`."""

_GRID: Final = 1024
"""
Samples of more distinct values than this are put on a grid as fine first: merging them pair by pair costs
their square.
"""

_FLOAT32_MAX: Final = float(np.finfo(np.float32).max)
"""Values are stored in 32 bits, some seven digits."""


class SampleSummary(BaseModel, frozen=True, extra="forbid"):
    """
    Clusters of samples: `counts[i]` of them about `values[i]`, their mean, in increasing order.

    The first is the lowest sample and the last the highest, exactly. Two summaries are merged by putting
    their clusters together, so a chart can draw an hour from the windows in it.

    An older server refuses a batch whose summaries have a field it does not know, so what else a value needs
    is an optional field of `LoggedMetrics`, never one here.
    """

    values: list[typing.Annotated[float, Field(ge=-_FLOAT32_MAX, le=_FLOAT32_MAX, allow_inf_nan=False)]] = (
        Field(min_length=1, max_length=_ACCEPTED_CLUSTERS)
    )
    counts: list[typing.Annotated[int, Field(gt=0, lt=2**32)]] = Field(
        min_length=1, max_length=_ACCEPTED_CLUSTERS
    )

    @model_validator(mode="after")
    def _check_shape(self) -> SampleSummary:
        if len(self.values) != len(self.counts):
            msg = f"{len(self.values)} values need as many counts, got {len(self.counts)}"
            raise ValueError(msg)
        if any(low >= high for low, high in zip(self.values, self.values[1:], strict=False)):
            msg = "values must be strictly increasing"
            raise ValueError(msg)
        return self

    @classmethod
    def of(cls, samples: Sequence[float], *, clusters: int = MAX_CLUSTERS) -> SampleSummary:
        """
        `samples` (finite, at least one) in at most `clusters` clusters (at least 3).

        The two neighbours whose merging loses the least (the squared distance it moves their samples) are
        merged until few enough are left, never the lowest or the highest. So values far apart stay apart,
        however few they are: a GPU that is busy or stalled keeps both levels, where evenly spaced percentiles
        would draw values between them it never had.
        """
        values, counts = _distinct(np.asarray(samples, dtype=np.float64))
        while len(values) > clusters:
            # What merging each inner cluster with the next would lose.
            left, right = counts[1:-2], counts[2:-1]
            lost = left * right / (left + right) * np.square(np.diff(values[1:-1]))
            at = int(np.argmin(lost)) + 1
            share = float(counts[at + 1]) / float(counts[at : at + 2].sum())
            low, high = float(values[at]), float(values[at + 1])
            # No higher than the higher, as rounding could make it, past the value after.
            values[at] = min(low + (high - low) * share, high)
            counts[at] = counts[at : at + 2].sum()
            values, counts = np.delete(values, at + 1), np.delete(counts, at + 1)
        return cls(values=values.tolist(), counts=counts.tolist())


def _distinct(
    samples: npt.NDArray[np.float64],
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.int64]]:
    """The distinct values of `samples`, in order, and how many there are of each: on a grid, if there are too many."""
    values: npt.NDArray[np.float64]
    counts: npt.NDArray[np.int64]
    values, counts = np.unique(samples, return_counts=True)
    if len(values) <= _GRID:
        return values, counts
    inner, weights = values[1:-1], counts[1:-1]
    ends = np.linspace(float(values[0]), float(values[-1]), _GRID + 1)[1:-1]
    first = np.flatnonzero(np.diff(np.searchsorted(ends, inner), prepend=-1))
    last = np.append(first[1:], len(inner)) - 1
    held: npt.NDArray[np.int64] = np.add.reduceat(weights, first)
    # Within the values each is the mean of, which rounding could put it past.
    means = np.clip(np.add.reduceat(inner * weights, first) / held, inner[first], inner[last])
    return np.concatenate([values[:1], means, values[-1:]]), np.concatenate([counts[:1], held, counts[-1:]])
