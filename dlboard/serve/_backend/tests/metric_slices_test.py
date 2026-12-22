"""`fetch_metric_slices`: a short series whole, and the lowest and highest value (and averages) of each slice of a long one."""

from __future__ import annotations

import itertools
import math
from typing import TYPE_CHECKING

import pandas as pd
import pendulum
import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from dlboard import models
from dlboard.conftest import EVERY_STORE_BACKEND, StoreBackend

if TYPE_CHECKING:
    from dlboard.plugins.data_stores.sqlite import SQLLiteStore

_START = pendulum.datetime(2026, 1, 1, tz="UTC")
_SLICES = 3
"""A series of more than twice this many rows is cut into at most this many slices."""
_KEYS = ("loss", "acc")

_Write = tuple[int, int, str, float | None]
"""One logged value: the run (by index), its step, its key and its value; a step logged again is re-sent."""
_Read = dict[tuple[int, str, object], float]
"""What a read returns: each value, by run, column and step."""


@pytest.fixture(params=EVERY_STORE_BACKEND)
def store_backend(request: pytest.FixtureRequest) -> StoreBackend:
    return request.param


def _logged(store: SQLLiteStore, experiment_id: int, writes: list[_Write]) -> tuple[int, list[int]]:
    """An experiment of its own with two runs that logged `writes`, one at a time, and the ids of the two."""
    shared = store.get_experiment(experiment_id)
    assert shared is not None
    experiment = store.create_experiment(models.NewExperiment(project_id=shared.project_id)).id
    runs = [store.create_run(models.NewRun(experiment_id=experiment)).id for _ in range(2)]
    store.log_metrics(
        models.LoggedMetrics(
            metrics={key: value},
            step=step,
            experiment_id=experiment,
            run_id=runs[run],
            timestamp_utc=_START.add(seconds=second),
        )
        for second, (run, step, key, value) in enumerate(writes)
    )
    return experiment, runs


def _read(frame: pd.DataFrame, runs: list[int]) -> _Read:
    return {
        (runs.index(row["run_id"]), column, row["step"]): row[column]
        for row in frame.to_dict("records")
        for column in frame.columns
        if column not in models.MetricColumn and not pd.isna(row[column])
    }


def _sliced(writes: list[_Write], smoothing: float) -> _Read:
    """What a read of `writes` must return, worked out from every value: slices of the least power of two that few make."""
    series: dict[tuple[int, str], list[tuple[int, float | None]]] = {}
    for run, step, key, value in writes:
        series.setdefault((run, key), []).append((step, value))
    long = {of: [step for step, _ in logged] for of, logged in series.items() if len(logged) > 2 * _SLICES}
    first = min((min(steps) for steps in long.values()), default=0)
    last = max((max(steps) for steps in long.values()), default=0)
    stride: int = next(2**n for n in itertools.count(1) if last // 2**n - first // 2**n < _SLICES)
    read: _Read = {}
    for (run, key), logged in series.items():
        newest = pd.Series(dict(logged), dtype=float).sort_index().dropna()
        if (run, key) not in long:
            read |= {(run, key, step): value for step, value in newest.items()}
            continue
        smoothed = newest.ewm(alpha=1 - smoothing, adjust=True).mean()
        for at in sorted({step // stride for step, _ in logged}):
            values = newest.loc[at * stride : (at + 1) * stride - 1]
            if values.empty:
                continue
            start = max(at * stride, min(long[run, key]))
            end = min((at + 1) * stride - 1, max(long[run, key]))
            read |= {
                (run, models.slice_low_column(key), start): values.min(),
                (run, key, end): values.max(),
                (run, models.slice_average_column(key, 0.0), end): values.mean(),
                (run, models.slice_average_column(key, smoothing), end): smoothed[values.index[-1]],
            }
    return read


@given(
    writes=st.lists(
        st.tuples(
            st.integers(0, 1),
            st.integers(-3, 40),
            st.sampled_from(_KEYS),
            st.none() | st.just(math.nan) | st.floats(-10, 10, allow_nan=False),
        ),
        max_size=40,
    ),
    smoothing=st.sampled_from([0.01, 0.6, 0.99]),
)
@example(writes=[(0, step, "loss", float(step)) for step in range(10)], smoothing=0.6).via("a long series")
@example(writes=[(0, step % 5, "loss", float(step)) for step in range(10)], smoothing=0.6).via(
    "a long series, every step of it logged twice"
)
@example(writes=[(0, 4, "loss", float(value)) for value in range(8)], smoothing=0.6).via("a single step")
@settings(max_examples=40, suppress_health_check=[HealthCheck.function_scoped_fixture])  # an experiment each
def test_a_sliced_read_is_each_short_series_whole_and_what_each_slice_of_a_long_one_spans(
    store: SQLLiteStore, experiment_id: int, writes: list[_Write], smoothing: float
) -> None:
    """The averages are of every value, however few slices they are drawn at: smoothing agrees with pandas over them all."""
    experiment, runs = _logged(store, experiment_id, writes)
    averages = frozenset(models.SliceAverage(None, weight) for weight in (0.0, smoothing))

    frame = store.fetch_metric_slices(
        experiment, models.MetricSlicing(slices=_SLICES, averages=averages), run_ids=None
    )

    assert _read(frame.to_frame(), runs) == pytest.approx(_sliced(writes, smoothing), abs=1e-12)


def test_an_average_is_read_of_only_the_metrics_it_was_asked_of(
    store: SQLLiteStore, experiment_id: int
) -> None:
    experiment, _ = _logged(
        store, experiment_id, [(0, step, key, 1.0) for step in range(10) for key in _KEYS]
    )
    slicing = models.MetricSlicing(
        slices=_SLICES, averages=frozenset({models.SliceAverage(frozenset({"loss"}), 0.6)})
    )

    frame = store.fetch_metric_slices(experiment, slicing, run_ids=None)

    averages = {key for key in frame.keys if key not in _KEYS} - {
        models.slice_low_column(key) for key in _KEYS
    }
    assert averages == {models.slice_average_column("loss", 0.6)}


def test_a_value_that_weighs_next_to_nothing_does_not_fail_the_read(
    store: SQLLiteStore, experiment_id: int
) -> None:
    """Postgres refuses a power, a product or a sum that a float cannot hold: a long slice weighs its first values by those."""
    values = [1e-300, 1e300, *([0.5] * 3000)]
    experiment, _ = _logged(
        store, experiment_id, [(0, step, "loss", value) for step, value in enumerate(values)]
    )
    slicing = models.MetricSlicing(
        slices=2, averages=frozenset(models.SliceAverage(None, weight) for weight in (0.01, 0.6))
    )

    frame = store.fetch_metric_slices(experiment, slicing, run_ids=None).to_frame()

    assert frame[models.slice_average_column("loss", 0.01)].iloc[-1] == pytest.approx(0.5)


def test_a_series_too_long_to_slice_is_a_sample(
    store: SQLLiteStore, experiment_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other series are cut as ever: which one is too long is each one's own."""
    monkeypatch.setenv("DLBOARD_SLICE_METRICS_UP_TO", "20")
    monkeypatch.setenv("DLBOARD_METRIC_SAMPLE_SIZE", "5")
    writes = [(0, step, "loss", float(step)) for step in range(40)]
    experiment, runs = _logged(
        store, experiment_id, [*writes, *((0, 2 * s, "acc", float(s)) for s in range(20))]
    )

    frame = store.fetch_metric_slices(experiment, models.MetricSlicing(slices=_SLICES), run_ids=None)

    read = _read(frame.to_frame(), runs)
    of_loss = {step: value for (_, column, step), value in read.items() if column == "loss"}
    assert 2 < len(of_loss) <= 5
    assert all(value == step for step, value in of_loss.items())
    assert models.slice_low_column("loss") not in frame.keys
    assert models.slice_low_column("acc") in frame.keys


def test_a_deleted_runs_long_series_is_not_read(
    store: SQLLiteStore, experiment_id: int, admin: models.User
) -> None:
    experiment, (kept, deleted) = _logged(
        store, experiment_id, [(run, step, "loss", 1.0) for run in range(2) for step in range(20)]
    )
    store.delete_run(deleted, admin)

    frame = store.fetch_metric_slices(experiment, models.MetricSlicing(slices=_SLICES), run_ids=None)

    assert set(frame.run_id) == {kept}
