"""The spread of a metric's samples over a grid of steps."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import numpy.typing as npt

from dlboard import models

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pandas as pd


def spreads(logged: pd.DataFrame, cells: Sequence[tuple[int, int]]) -> list[models.SeriesBand]:
    """
    For each run and key of `logged` (a `MetricRow`'s columns, a row a value), the spread of its values in each of `cells`.

    A cell is some steps: those after its first number, up to and including its second. Each band is at the last
    step its run logged in the cell, and its group is the key.
    """
    line = logged.groupby(["run_id", "key"]).ngroup().to_numpy()
    cell = line * len(cells) + np.searchsorted([until for _, until in cells], logged["step"])
    # Every value by its line's cell and lowest first: a cell is then a stretch of them.
    row = np.lexsort((logged["value"], cell))
    values = logged["value"].to_numpy()[row]
    first = np.flatnonzero(np.diff(cell[row], prepend=-1))
    samples: npt.NDArray[np.int64] = np.diff(first, append=len(row))
    # Nearest-rank, as `fetch_series_band`'s.
    p25, median, p75 = values[first + np.ceil(np.outer((0.25, 0.5, 0.75), samples)).astype(np.int64) - 1]
    columns = (
        logged["run_id"].to_numpy()[row[first]],
        logged["key"].to_numpy()[row[first]],
        np.maximum.reduceat(logged["step"].to_numpy()[row], first),
        samples,
        values[first],
        p25,
        median,
        p75,
        values[first + samples - 1],
        np.add.reduceat(values, first) / samples,
    )
    return [
        models.SeriesBand(*band, minimum_key="", maximum_key="")
        for band in zip(*(column.tolist() for column in columns), strict=True)
    ]
