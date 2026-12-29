"""
`fetch_metric_slices`: a short series whole, and the lowest and highest value (and averages) of each slice of
a long one.
"""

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
from dlboard.conftest import EVERY_STORE_BACKEND, StoreBackend, recorded_statements

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    import sqlalchemy as sa

    from dlboard.plugins.data_stores.sqlite import SQLLiteStore
    from dlboard.serve._backend._metric_frame import MetricFrame

_START = pendulum.datetime(2026, 1, 1, tz="UTC")
_SLICES = 3
"""A series of more than twice this many rows is cut into at most this many slices."""
_KEYS = ("loss", "acc")

_Write = tuple[int, int, str, float | None]
"""One logged value: the run (by index), its step, its key and its value; a step logged again is re-sent."""
_Read = dict[tuple[int, str, int], float]
"""What a read returns: each value, by run, column and step."""


@pytest.fixture(params=EVERY_STORE_BACKEND)
def store_backend(request: pytest.FixtureRequest) -> StoreBackend:
    return request.param


def _logged(
    store: SQLLiteStore, experiment_id: models.ExperimentId, writes: list[_Write], *, runs_of_it: int = 2
) -> tuple[models.ExperimentId, list[models.RunId]]:
    """An experiment of its own whose runs logged `writes`, one at a time, and the ids of the runs."""
    shared = store.get_experiment(experiment_id)
    assert shared is not None
    experiment = store.create_experiment(models.NewExperiment(project_id=shared.project_id)).id
    runs = [store.create_run(models.NewRun(experiment_id=experiment)).id for _ in range(runs_of_it)]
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


def _read(frame: pd.DataFrame, runs: list[models.RunId]) -> _Read:
    return {
        (runs.index(row["run_id"]), column, row["step"]): row[column]
        for row in frame.to_dict("records")
        for column in frame.columns
        if column not in models.MetricColumn and not pd.isna(row[column])
    }


def _sliced(writes: list[_Write], smoothing: float) -> _Read:
    """
    What a read of `writes` must return, worked out from every value: slices of the least power of two that
    few make.
    """
    series: dict[tuple[int, str], list[tuple[int, float | None]]] = {}
    for run, step, key, value in writes:
        series.setdefault((run, key), []).append((step, value))
    long = {of: [step for step, _ in logged] for of, logged in series.items() if len(logged) > 2 * _SLICES}

    def width(metric: str) -> int:
        """
        How many steps a slice of `metric` spans: as few as its own long runs need, whatever another metric
        logged.
        """
        steps = [step for (_, key), logged in long.items() if key == metric for step in logged]
        return next(2**n for n in itertools.count(1) if max(steps) // 2**n - min(steps) // 2**n < _SLICES)

    read: _Read = {}
    for (run, key), logged in series.items():
        newest = pd.Series(dict(logged), dtype=float).sort_index().dropna()
        if (run, key) not in long:
            read |= {
                (run, key, step): value
                for step, value in zip(newest.index.tolist(), newest.tolist(), strict=True)
            }
            continue
        smoothed = newest.ewm(alpha=1 - smoothing, adjust=True).mean()
        stride = width(key)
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
@example(
    writes=[*((0, step, "loss", 1.0) for step in range(40)), *((0, step, "acc", 1.0) for step in range(10))],
    smoothing=0.6,
).via("a metric beside a longer one")
@example(writes=[(0, 4, "loss", float(value)) for value in range(8)], smoothing=0.6).via("a single step")
@settings(max_examples=40, suppress_health_check=[HealthCheck.function_scoped_fixture])  # an experiment each
def test_a_sliced_read_is_each_short_series_whole_and_what_each_slice_of_a_long_one_spans(
    store: SQLLiteStore, experiment_id: models.ExperimentId, writes: list[_Write], smoothing: float
) -> None:
    """
    The averages are of every value, however few slices they are drawn at: smoothing agrees with pandas over
    them all.
    """
    experiment, runs = _logged(store, experiment_id, writes)
    averages = frozenset(models.SliceAverage(None, weight) for weight in (0.0, smoothing))

    frame = store.fetch_metric_slices(
        experiment, models.MetricSlicing(slices=_SLICES, averages=averages), run_ids=None
    )

    assert _read(frame.to_frame(), runs) == pytest.approx(_sliced(writes, smoothing), abs=1e-12)


def test_an_average_is_read_of_only_the_metrics_it_was_asked_of(
    store: SQLLiteStore, experiment_id: models.ExperimentId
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


def test_metrics_each_averaged_in_their_own_way_are_read_as_often_as_metrics_averaged_alike(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    experiment, _ = _logged(
        store, experiment_id, [(0, step, key, float(step)) for step in range(10) for key in _KEYS]
    )

    def read(*averages: models.SliceAverage) -> tuple[int, MetricFrame]:
        slicing = models.MetricSlicing(slices=_SLICES, averages=frozenset(averages))
        with recorded_statements(store._engine) as statements:
            frame = store.fetch_metric_slices(experiment, slicing, run_ids=None)
        return len(statements), frame

    loss, acc = (frozenset({key}) for key in _KEYS)
    asked_alike, _ = read(models.SliceAverage(None, 0.6))
    asked, frame = read(*(models.SliceAverage(*of) for of in ((loss, 0.6), (acc, 0.0), (acc, 0.9))))

    assert asked == asked_alike
    assert {key for key in frame.keys if key not in {*_KEYS, *map(models.slice_low_column, _KEYS)}} == {
        models.slice_average_column("loss", 0.6),
        models.slice_average_column("acc", 0.0),
        models.slice_average_column("acc", 0.9),
    }


def test_a_value_that_weighs_next_to_nothing_does_not_fail_the_read(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    """
    Postgres refuses a power, a product or a sum that a float cannot hold: a long slice weighs its first
    values by those.
    """
    values = [1e-300, 1e300, *([0.5] * 3000)]
    experiment, _ = _logged(
        store, experiment_id, [(0, step, "loss", value) for step, value in enumerate(values)]
    )
    slicing = models.MetricSlicing(
        slices=2, averages=frozenset(models.SliceAverage(None, weight) for weight in (0.01, 0.6))
    )

    frame = store.fetch_metric_slices(experiment, slicing, run_ids=None).to_frame()

    assert frame[models.slice_average_column("loss", 0.01)].iloc[-1] == pytest.approx(0.5)


@given(
    lengths=st.lists(st.fixed_dictionaries(dict.fromkeys(_KEYS, st.integers(0, 12))), max_size=5),
    limit=st.integers(1, 30),
)
@example(lengths=[{"loss": 2, "acc": 2}, *([{"loss": 12, "acc": 7}] * 3)], limit=24).via(
    "two runs that fit exactly, a short one, and a metric of which all three fit"
)
@example(lengths=[{"loss": 8, "acc": 0}] * 2, limit=5).via("a newest run past the limit on its own")
@settings(max_examples=30, suppress_health_check=[HealthCheck.function_scoped_fixture])  # an experiment each
def test_past_the_limit_the_newest_runs_that_fit_are_read_as_if_alone_and_the_others_are_named(
    store: SQLLiteStore, experiment_id: models.ExperimentId, lengths: list[dict[str, int]], limit: int
) -> None:
    """Never less of a run: which are left out is each metric's own, and a run short enough to draw whole never is."""
    shared = store.get_experiment(experiment_id)
    assert shared is not None
    experiment = store.create_experiment(models.NewExperiment(project_id=shared.project_id)).id
    runs = [store.create_run(models.NewRun(experiment_id=experiment)).id for _ in lengths]
    store.log_metrics(
        models.LoggedMetrics(
            metrics={key: float(step) for key in _KEYS if step < logged[key]},
            step=3 * step,
            experiment_id=experiment,
            run_id=run,
            timestamp_utc=_START.add(seconds=step),
        )
        for run, logged in zip(runs, lengths, strict=True)
        for step in range(max(logged.values()))
    )

    def read(keys: frozenset[str], of_runs: Iterable[models.RunId], values: int) -> _Read:
        slicing = models.MetricSlicing(slices=_SLICES)
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DLBOARD_MAX_METRIC_VALUES", str(values))
            frame = store.fetch_metric_slices(experiment, slicing, keys=keys, run_ids=frozenset(of_runs))
        return _read(frame.to_frame(), runs)

    expected: _Read = {}
    for key in _KEYS:
        held = {run: logged[key] for run, logged in zip(runs, lengths, strict=True)}
        newest_first = [run for run in reversed(runs) if held[run] > 2 * _SLICES]
        totals = itertools.accumulate(held[run] for run in newest_first)
        left_out = {
            run
            for turn, (run, total) in enumerate(zip(newest_first, totals, strict=True))
            if turn and total > limit
        }
        expected |= read(frozenset({key}), set(runs) - left_out, 1000)
        expected |= {(runs.index(run), models.left_out_column(key), 0): 1.0 for run in left_out}

    assert read(frozenset(_KEYS), runs, limit) == expected


def test_the_newest_runs_that_fit_are_read_at_every_step_and_the_others_are_named(
    store: SQLLiteStore, experiment_id: models.ExperimentId, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`NEWEST_RUNS`: a metric that all fit of is read of every run, beside one that they do not."""
    many, few = 2 * models.DEFAULT_SLICES + 1, 5
    experiment, (oldest, short, *newest) = _logged(
        store,
        experiment_id,
        [
            (run, step, key, float(step))
            for run, steps in enumerate((many, few, many, many))
            for step in range(steps)
            for key in (("loss", "acc") if step < few else ("loss",))
        ],
        runs_of_it=4,
    )
    whole = store.fetch_metrics(experiment, run_ids=None).to_frame()
    monkeypatch.setenv("DLBOARD_MAX_METRIC_VALUES", str(2 * many))

    read = store.fetch_metrics(
        experiment, run_ids=None, reduction=models.MetricReduction.NEWEST_RUNS
    ).to_frame()

    unread = models.left_out_column("loss")
    assert read.loc[read[unread].notna(), ["run_id", "step"]].to_numpy().tolist() == [[oldest, 0]]
    counted = read.groupby("run_id")[["loss", "acc"]].count()
    assert counted.loss.to_dict() == {oldest: 0, short: few, **dict.fromkeys(newest, many)}
    assert set(counted.acc) == {few}
    drawn = whole[whole.run_id != oldest].reset_index(drop=True)
    pd.testing.assert_frame_equal(
        read.loc[read.run_id != oldest, drawn.columns].reset_index(drop=True), drawn
    )


def test_a_deleted_runs_long_series_is_not_read(
    store: SQLLiteStore, experiment_id: models.ExperimentId, admin: models.User
) -> None:
    experiment, (kept, deleted) = _logged(
        store, experiment_id, [(run, step, "loss", 1.0) for run in range(2) for step in range(20)]
    )
    store.delete_run(deleted, admin)

    frame = store.fetch_metric_slices(experiment, models.MetricSlicing(slices=_SLICES), run_ids=None)

    assert set(frame.run_id) == {kept}


@pytest.mark.parametrize(
    "arrived",
    [pytest.param(range(64, 100), id="as the run trains on"), pytest.param(range(-70, 0), id="backfilled")],
)
def test_what_is_logged_while_a_long_series_is_read_is_whole_slices_of_its_own(
    store: SQLLiteStore,
    experiment_id: models.ExperimentId,
    monkeypatch: pytest.MonkeyPatch,
    arrived: Iterable[int],
) -> None:
    """A chart pairs each slice's first step with its last (`line_chart`), however far its series has got since."""
    experiment, runs = _logged(
        store, experiment_id, [(0, step, "loss", float(step)) for step in range(64)], runs_of_it=1
    )
    past_the_limit = store._past_the_limit

    def log_more(
        conn: sa.Connection,
        of: models.ExperimentId,
        long: Mapping[tuple[models.RunId, str], tuple[int, int]],
        limit: int,
    ) -> set[tuple[models.RunId, str]]:
        store.log_metrics(
            models.LoggedMetrics(
                metrics={"loss": float(step)},
                step=step,
                experiment_id=experiment,
                run_id=runs[0],
                timestamp_utc=_START.add(days=1, seconds=step),
            )
            for step in arrived
        )
        return past_the_limit(conn, of, long, limit)

    monkeypatch.setattr(store, "_past_the_limit", log_more)
    average = models.slice_average_column("loss", 0.6)
    slicing = models.MetricSlicing(
        slices=_SLICES, averages=frozenset({models.SliceAverage(frozenset({"loss"}), 0.6)})
    )

    frame = store.fetch_metric_slices(experiment, slicing, run_ids=None).to_frame()

    starts = frame.loc[frame[models.slice_low_column("loss")].notna(), "step"].tolist()
    ends = frame.loc[frame["loss"].notna(), "step"].tolist()
    assert len(starts) == len(ends)
    assert all(start <= end for start, end in zip(starts, ends, strict=True))
    assert all(end < start for end, start in zip(ends[:-1], starts[1:], strict=True))
    # SQLite reads all of it as it stood at first, and Postgres each statement as it stands by then.
    logged = sorted(step for step in {*range(64), *arrived} if step <= frame["loss"].max())
    curve = pd.Series(logged, dtype=float).ewm(alpha=0.4, adjust=True).mean()
    assert frame[average].dropna().iloc[-1] == pytest.approx(curve.iloc[-1])
