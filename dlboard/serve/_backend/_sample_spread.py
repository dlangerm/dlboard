"""The spread of a metric's samples over a grid of steps, from the summaries its values were logged with."""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

import numpy as np
import numpy.typing as npt

from dlboard import models
from dlboard.serve import sql

if TYPE_CHECKING:
    from collections.abc import Sequence


class SampledRow(NamedTuple):
    """A logged value, and the clusters of the samples it is the mean of, as they are stored; none for a value alone."""

    key: str
    run_id: int
    step: int
    value: float
    clusters: bytes | None


def spreads(rows: Sequence[SampledRow], cells: Sequence[tuple[int, int]]) -> list[models.SeriesBand]:
    """
    For each run and key of `rows`, the spread of all its samples in each of `cells` (after, up to and including) of steps.

    The clusters of every value in a cell are read as one distribution, so a cell's is that of its samples, not of its values'
    means. A value logged alone is a sample of its own. Each band is at the last step its run logged in the cell, and its group
    is the key.
    """
    if not rows:
        return []
    summarized, alone = [row for row in rows if row.clusters], [row for row in rows if not row.clusters]
    rows = [*summarized, *alone]
    clusters = np.frombuffer(b"".join(row.clusters or b"" for row in summarized), dtype=sql.CLUSTER)
    values = np.concatenate([clusters["value"], [row.value for row in alone]], dtype=np.float64)
    counts = np.concatenate([clusters["count"], np.ones(len(alone), dtype=np.int64)], dtype=np.int64)
    lines = sorted({(row.run_id, row.key) for row in rows})
    numbered = {line: at for at, line in enumerate(lines)}
    line = np.array([numbered[row.run_id, row.key] for row in rows])
    steps = np.array([row.step for row in rows])
    cell = np.searchsorted([until for _, until in cells], steps)
    # Every cluster under the cell of the line it is in, lowest first: a cell is then a stretch of them.
    held = [len(row.clusters) // sql.CLUSTER.itemsize if row.clusters else 1 for row in rows]
    where = np.repeat(line * len(cells) + cell, held)
    order = np.lexsort((values, where))
    where, values, counts = where[order], values[order], counts[order]
    at: npt.NDArray[np.int64]
    first: npt.NDArray[np.int64]
    at, first = np.unique(where, return_index=True)
    last = np.append(first[1:], len(where)) - 1
    samples: npt.NDArray[np.int64] = np.add.reduceat(counts, first)
    means: npt.NDArray[np.float64] = np.add.reduceat(values * counts, first) / samples
    through = np.cumsum(counts)
    before = through[first] - counts[first]
    last_step = np.full(len(lines) * len(cells), steps.min())
    np.maximum.at(last_step, line * len(cells) + cell, steps)
    # Nearest-rank, as `fetch_series_band`'s: the first cluster that reaches the quantile's share of the cell's samples.
    ranks = [before + np.ceil(share * samples).astype(np.int64) for share in (0.25, 0.5, 0.75)]
    p25, median, p75 = ([float(values[at]) for at in np.searchsorted(through, rank)] for rank in ranks)
    return [
        models.SeriesBand(
            *lines[of // len(cells)],
            step=int(last_step[of]),
            count=int(samples[i]),
            minimum=float(values[first[i]]),
            p25=p25[i],
            median=median[i],
            p75=p75[i],
            maximum=float(values[last[i]]),
            mean=float(means[i]),
            minimum_key="",
            maximum_key="",
        )
        for i, of in enumerate(map(int, at))
    ]
