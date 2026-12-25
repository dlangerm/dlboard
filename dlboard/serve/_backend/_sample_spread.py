"""The spread of a metric's samples over a grid of steps, from the summaries its values were logged with."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import numpy.typing as npt
import pandas as pd

from dlboard import models
from dlboard.serve import sql

if TYPE_CHECKING:
    from collections.abc import Sequence


def spreads(logged: pd.DataFrame, cells: Sequence[tuple[int, int]]) -> list[models.SeriesBand]:
    """
    For each run and key of `logged`, the spread of all its samples in each of `cells`.

    `logged` is a row a value: a `MetricRow`'s columns, and the `clusters` of the samples it is the mean of,
    as they are stored (none for a value alone).

    A cell is some steps: those after its first number, up to and including its second. The clusters of every
    value in a cell are read as one distribution, so a cell's is that of its samples, not of its values'
    means. A value logged alone is a sample of its own. Each band is at the last step its run logged in the
    cell, and its group is the key.
    """
    summarized = logged["clusters"].notna()
    alone = logged[~summarized]
    logged = pd.concat([logged[summarized], alone])
    clusters = np.frombuffer(b"".join(logged["clusters"].dropna()), dtype=sql.CLUSTER)
    values = np.concatenate([clusters["value"], alone["value"]], dtype=np.float64)
    counts = np.concatenate([clusters["count"], np.ones(len(alone))], dtype=np.int64, casting="unsafe")
    line = logged.groupby(["run_id", "key"]).ngroup().to_numpy()
    cell = line * len(cells) + np.searchsorted([until for _, until in cells], logged["step"])
    # Every cluster under the value it is of, by its line's cell and lowest first: a cell is then a stretch of
    # them.
    held = logged["clusters"].str.len().fillna(sql.CLUSTER.itemsize).astype("int64") // sql.CLUSTER.itemsize
    row = np.repeat(np.arange(len(logged)), held)
    order = np.lexsort((values, cell[row]))
    row, values, counts = row[order], values[order], counts[order]
    first = np.flatnonzero(np.diff(cell[row], prepend=-1))
    samples: npt.NDArray[np.int64] = np.add.reduceat(counts, first)
    through = np.cumsum(counts)
    # Nearest-rank, as `fetch_series_band`'s: the first cluster that reaches the quantile's share of the
    # cell's samples.
    ranks = through[first] - counts[first] + np.ceil(np.outer((0.25, 0.5, 0.75), samples)).astype(np.int64)
    p25, median, p75 = values[np.searchsorted(through, ranks)]
    columns = (
        logged["run_id"].to_numpy()[row[first]],
        logged["key"].to_numpy()[row[first]],
        np.maximum.reduceat(logged["step"].to_numpy()[row], first),
        samples,
        values[first],
        p25,
        median,
        p75,
        values[np.append(first[1:], len(row)) - 1],
        np.add.reduceat(values * counts, first) / samples,
    )
    return [
        models.SeriesBand(*band, minimum_key="", maximum_key="")
        for band in zip(*(column.tolist() for column in columns), strict=True)
    ]
