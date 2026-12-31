"""
`MetricFrame`: a `DataStore`'s own wide-form view of logged metrics, and what reads them.

Split out of `dlboard.models._metric` -- pandas is a server-only dependency, and a client never
touches any of these three (it only ever constructs a `LoggedMetrics` to send, never reads one back
in wide form).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

import numpy as np
import pandas as pd

from dlboard.models._ids import RunId
from dlboard.models._metric import MetricColumn

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from dlboard.serve._backend._sql import AnyRow


class MetricKeySummary(NamedTuple):
    """One metric key logged in an experiment, summarized without fetching its values."""

    key: str
    max_steps_per_run: int
    """
    The longest span, in steps, that one of the newest runs logged this key over (its last step less its first, plus
    one), or 0 if none of them logged it. An upper bound on the most steps a run logged, but exactly 1 when no such run
    logged more than one step -- one value per run, a natural fit for a bar chart.
    """


class MetricRow(NamedTuple):
    """One stored metric value -- the exact row shape `DataStore.fetch_metrics` reads, in insertion order."""

    run_id: RunId
    step: int
    key: str
    value: float | None
    timestamp_utc: str | datetime | None
    """ISO-8601 as stored, or an aware datetime; `None` for a row that was not logged itself."""


def _last_valid(values: np.ndarray) -> np.ndarray:
    """Per column, the last value that is not NaN, and NaN where a column has none: `groupby(...).last()` in numpy."""
    valid = ~np.isnan(values)
    from_the_end = np.argmax(valid[::-1], axis=0)
    last = values[values.shape[0] - 1 - from_the_end, np.arange(values.shape[1])]
    return np.where(valid.any(axis=0), last, np.nan)


_KEY, _VALUE = MetricRow._fields[2], MetricRow._fields[3]
_INDEX = [MetricColumn.RUN_ID, MetricColumn.STEP]
_ROW = "row"
"""Which of a frame's rows, by position, one of its `_times` is of."""


@dataclass(frozen=True)
class MetricFrame:
    """
    Metrics in wide form: one row per `(run_id, step)`, one `float64` column per metric key.

    Only ever built by `from_rows`, which is what makes these hold: the `MetricColumn`s are always
    present with fixed dtypes, `(run_id, step)` is unique and sorted, and `keys` is exactly the set
    of every other column. Metric *names* are data, so they can't be typed statically -- read them
    through `keys`/`values`, and hand `to_frame()` to the (untyped) chart layer.
    """

    keys: frozenset[str]
    _frame: pd.DataFrame = field(repr=False)
    _times: pd.DataFrame = field(repr=False)
    """
    When each key was logged (`_ROW`, `_KEY` and `MetricColumn.TIMESTAMP_UTC`), at the rows whose keys were not all
    logged at once: `select` gives such a row the time of the keys it keeps.
    """

    @classmethod
    def from_rows(
        cls,
        rows: Iterable[AnyRow | MetricRow],
        more: Iterable[pd.DataFrame] = (),
    ) -> MetricFrame:
        """
        Pivot stored rows (a `MetricRow` each, or a result row of its columns), in the order they were written, into wide form.

        A key logged more than once at the same `(run_id, step)` keeps the value written *last*; a
        row's timestamp is the earliest of those logged at its `(run_id, step)`. `more` is rows already in
        columns.
        """
        long = pd.DataFrame(rows, columns=list(MetricRow._fields))
        if parts := [part for part in (long, *more) if not part.empty]:
            long = pd.concat(parts, ignore_index=True)
        long = long.drop_duplicates(subset=[*_INDEX, _KEY], keep="last")
        long[MetricColumn.TIMESTAMP_UTC] = pd.to_datetime(
            long[MetricColumn.TIMESTAMP_UTC], utc=True, format="ISO8601"
        )
        keys = frozenset[str](long[_KEY])
        if reserved := sorted(keys & set(MetricColumn)):
            msg = f"Stored metrics use reserved column names {reserved}"
            raise ValueError(msg)
        # Typed before the pivot: a cast of the wide frame afterwards visits every key column, and that is slow.
        long = long.astype({MetricColumn.RUN_ID: "int64", MetricColumn.STEP: "int64", _VALUE: "float64"})
        values = long.pivot(index=_INDEX, columns=_KEY, values=_VALUE)
        by_row = long.groupby(_INDEX)
        timestamps = by_row[MetricColumn.TIMESTAMP_UTC].min()
        frame = values.join(timestamps).reset_index()
        frame.columns.name = None
        # The pivot and the grouping both sort their rows, so a group's number is its row's position. The times are
        # compared as numbers, as comparing them as timestamps takes as long as all the rest.
        row = by_row.ngroup().to_numpy()
        logged = long[MetricColumn.TIMESTAMP_UTC].astype("int64").to_numpy()
        apart = np.zeros(len(frame), dtype=bool)
        apart[row[logged != timestamps.astype("int64").to_numpy()[row]]] = True
        times = long[[_KEY, MetricColumn.TIMESTAMP_UTC]].assign(**{_ROW: row})
        return cls(keys, frame, times[apart[row]])

    @classmethod
    def merged(cls, frames: Iterable[MetricFrame]) -> pd.DataFrame:
        """
        Every row and key of `frames`, for the (untyped) chart layer: a row is wherever any of them has one.

        For a panel whose charts need different `MetricReduction`s of different keys, which is why no key may be
        in two frames: whichever came first would silently win.
        """
        frames = list(frames)
        if len(frames) <= 1:
            return (frames[0] if frames else cls.from_rows([])).to_frame()
        counted = Counter(key for frame in frames for key in frame.keys)
        if shared := sorted(key for key, count in counted.items() if count > 1):
            msg = f"Metrics fetched more than once cannot be merged: {shared}"
            raise ValueError(msg)
        return (
            pd.concat([frame._frame for frame in frames], ignore_index=True)  # noqa: SLF001
            .groupby(_INDEX, as_index=False)
            .agg(dict.fromkeys(counted, "first") | {MetricColumn.TIMESTAMP_UTC: "min"})
        )

    @classmethod
    def stacked(cls, frames: Iterable[MetricFrame]) -> MetricFrame:
        """
        One frame with the rows of every one of `frames`, which are of different runs (an experiment's each).

        A key one of them lacks is blank in its rows. Unlike `merged`, the frames may share keys: it is the same
        metrics logged by other runs. They may not share a run, whose rows would be one row's to say.
        """
        frames = list(frames)
        if len(frames) <= 1:
            return frames[0] if frames else cls.from_rows([])
        wide = pd.concat([frame._frame for frame in frames], ignore_index=True)  # noqa: SLF001
        if wide.duplicated(_INDEX).any():
            msg = "Metrics of the same run cannot be stacked"
            raise ValueError(msg)
        wide = wide.sort_values(_INDEX)
        moved_to = np.argsort(wide.index.to_numpy())  # where each row of `frames`, one after another, went
        starts = np.cumsum([0, *(len(frame._frame) for frame in frames[:-1])])  # noqa: SLF001
        times = [
            frame._times.assign(**{_ROW: moved_to[start + frame._times[_ROW].to_numpy()]})  # noqa: SLF001
            for frame, start in zip(frames, starts, strict=True)
        ]
        return cls(
            frozenset().union(*(frame.keys for frame in frames)),
            wide.reset_index(drop=True),
            pd.concat(times, ignore_index=True),
        )

    @property
    def run_id(self) -> pd.Series[int]:
        return self._frame[MetricColumn.RUN_ID]

    @property
    def step(self) -> pd.Series[int]:
        return self._frame[MetricColumn.STEP]

    @property
    def timestamp_utc(self) -> pd.Series[pd.Timestamp]:
        return self._frame[MetricColumn.TIMESTAMP_UTC]

    def values(self, key: str) -> pd.Series[float]:
        if key not in self.keys:
            raise KeyError(key)
        return self._frame[key]

    def latest_per_run(self) -> dict[RunId, dict[str, float]]:
        """
        Each run's latest value of every key it has logged, for a frame of `MetricReduction.LATEST` rows.

        Each key has one row per run there, so the last value of a key in a run is that value, and a `NaN` (no value)
        is left out. Done in numpy: a pandas groupby over thousands of columns is what made this slow.
        """
        keys = sorted(self.keys)
        runs = np.asarray(self._frame[MetricColumn.RUN_ID], dtype="int64")
        if not runs.size:
            return {}
        values = np.asarray(self._frame[keys], dtype="float64")
        # One stable sort groups the runs' rows and keeps each run's rows in the frame's order, which is step order; a mask
        # per run would read every row once for each run, and a comparison can have thousands of them.
        by_run = np.argsort(runs, kind="stable")
        first_of_each = np.flatnonzero(np.diff(runs[by_run], prepend=runs[by_run][:1] - 1))
        latest: dict[RunId, dict[str, float]] = {}
        for rows in np.split(by_run, first_of_each[1:]):
            column_values = _last_valid(values[rows])
            latest[RunId(int(runs[rows[0]]))] = {
                key: float(value)
                for key, value in zip(keys, column_values, strict=True)
                if not np.isnan(value)
            }
        return latest

    def to_frame(self) -> pd.DataFrame:
        """A copy of the underlying dataframe, for the (untyped) chart layer."""
        return self._frame.copy()

    def select(self, keys: Iterable[str]) -> MetricFrame:
        """
        Just the metrics `keys` names (of the ones this frame has), over the same rows.

        A row is stamped with the earliest of their own times, as it is when they are read alone, so what else was read
        never moves a chart's points. One with nothing logged under them keeps the time it had.
        """
        kept = self.keys & frozenset(keys)
        frame = self._frame[[c for c in self._frame.columns if c in kept or c not in self.keys]]
        times = self._times[self._times[_KEY].isin(kept)]
        if len(times) < len(self._times):
            own = times.groupby(_ROW)[MetricColumn.TIMESTAMP_UTC].min()
            stamped = frame[MetricColumn.TIMESTAMP_UTC].copy()
            stamped.iloc[own.index.to_numpy()] = own
            frame = frame.assign(**{MetricColumn.TIMESTAMP_UTC: stamped})
        return MetricFrame(kept, frame, times)
