"""`fetch_metrics`' `SAMPLED` read: a short series whole, a long one at the newest write in each cell of its steps."""

from __future__ import annotations

import itertools
import math
from typing import TYPE_CHECKING, NamedTuple

import pandas as pd
import pendulum
import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from dlboard import models
from dlboard.conftest import EVERY_STORE_BACKEND, StoreBackend

if TYPE_CHECKING:
    from dlboard.plugins.data_stores.sqlite import SQLLiteStore

_TS = pendulum.datetime(2026, 1, 1, tz="UTC")
_WHOLE, _POINTS = 4, 3
"""A series of more than `_WHOLE` rows is sampled, at no more than `_POINTS` steps unless a read asks for another size."""

_Write = tuple[int, int, str, float | None]
"""One logged value: the run (by index), its step, its key and its value; a step logged again is re-sent."""


class _Read(NamedTuple):
    """
    What a sampled read asks for.

    The keys by name (or every key), which runs (by index; every one, if `None`), the sample's size (the server's, if
    `None`), and the steps it is of (every one, if `None`).
    """

    named: bool
    asked: set[int] | None
    size: int | None
    steps: models.StepRange | None


@pytest.fixture(params=EVERY_STORE_BACKEND)
def store_backend(request: pytest.FixtureRequest) -> StoreBackend:
    return request.param


@pytest.fixture(autouse=True)
def _small_samples(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DLBOARD_SAMPLE_METRICS_OVER", str(_WHOLE))
    monkeypatch.setenv("DLBOARD_METRIC_SAMPLE_SIZE", str(_POINTS))


def _sampled(writes: list[_Write], asked: set[int] | None, read: _Read) -> dict[tuple[int, str, int], float]:
    """
    What a sampled read of the `asked` runs must return, worked out from what was written: each value, by run, key and step.

    Of a series, only its writes at the `read`'s steps count. A sample is of the `read`'s size of values (`_POINTS` if
    `None`). A series of more than `_WHOLE` rows, and more than its sample,
    keeps only the newest write of the last step in each cell of its steps, the cells `stride` steps apart from a
    multiple of it, with `stride` the smallest power of two that makes that many cells or fewer. A missing value (`None`
    or NaN) is no value.
    """
    series: dict[tuple[int, str], list[tuple[int, float | None]]] = {}
    span = read.steps
    for run, step, key, value in writes:
        if (asked is None or run in asked) and (span is None or span.first <= step <= span.last):
            series.setdefault((run, key), []).append((step, value))
    points = _POINTS if read.size is None else read.size
    sampled: dict[tuple[int, str, int], float] = {}
    for (run, key), logged in series.items():
        newest = dict(logged)
        steps = sorted(newest)
        if len(logged) > max(_WHOLE, points):
            first, last = steps[0], steps[-1]
            stride = next(
                2**n for n in itertools.count() if (last - 1) // 2**n - (first - 1) // 2**n < points
            )
            steps = [max(cell) for _, cell in itertools.groupby(steps, key=lambda step: (step - 1) // stride)]
        sampled.update(
            {
                (run, key, step): value
                for step in steps
                if (value := newest[step]) is not None and not math.isnan(value)
            }
        )
    return sampled


@given(
    writes=st.lists(
        st.tuples(
            st.integers(0, 1),
            st.integers(-3, 40),
            st.sampled_from(["loss", "acc"]),
            st.none() | st.just(math.nan) | st.floats(-10, 10, allow_nan=False),
        ),
        max_size=24,
    ),
    read=st.builds(
        _Read,
        named=st.booleans(),
        asked=st.none() | st.sets(st.integers(0, 2)),
        size=st.none() | st.integers(models.MIN_SAMPLE_SIZE, 6),
        steps=st.none()
        | st.builds(
            models.StepRange.between, st.none() | st.integers(-3, 40), st.none() | st.integers(-3, 40)
        ),
    ),
)
@example(
    writes=[(0, step, "loss", float(step)) for step in range(10)],
    read=_Read(named=True, asked=None, size=None, steps=None),
).via("a series long enough to sample")
@example(
    writes=[(0, step, "loss", float(step)) for step in range(-3, 10)],
    read=_Read(named=True, asked=None, size=models.MIN_SAMPLE_SIZE, steps=None),
).via("the smallest sample of a series on both sides of step 1, which no one span can hold")
@example(
    writes=[(0, step, "loss", float(step)) for step in range(40)],
    read=_Read(named=True, asked=None, size=None, steps=models.StepRange(10, 12)),
).via("a long series zoomed into steps few enough to read whole")
@example(
    writes=[(0, step, "loss", float(step)) for step in range(40)],
    read=_Read(named=True, asked=None, size=None, steps=models.StepRange(6, 30)),
).via("a span whose first cell starts before it and whose last ends after it")
@settings(max_examples=40, suppress_health_check=[HealthCheck.function_scoped_fixture])  # an experiment each
def test_a_sampled_read_is_each_short_series_whole_and_each_long_one_at_the_end_of_each_cell(
    store: SQLLiteStore, experiment_id: int, writes: list[_Write], read: _Read
) -> None:
    """A run not asked for is left out, and so is a deleted one (the third, which logs as the first does)."""
    shared = store.get_experiment(experiment_id)
    assert shared is not None
    experiment = store.create_experiment(models.NewExperiment(project_id=shared.project_id)).id
    runs = [store.create_run(models.NewRun(experiment_id=experiment)) for _ in range(3)]
    for run, step, key, value in [
        *writes,
        *((2, step, key, value) for run, step, key, value in writes if run == 0),
    ]:
        store.log_metrics(
            [
                models.LoggedMetrics(
                    metrics={key: value},
                    step=step,
                    experiment_id=experiment,
                    run_id=runs[run].id,
                    timestamp_utc=_TS,
                )
            ]
        )
    store.delete_run(runs[2].id, store.get_or_create_user(models.Principal.unverified("alice")))

    named, asked, size, steps = read
    frame = store.fetch_metrics(
        experiment,
        keys=frozenset({"loss", "acc"}) if named else None,
        run_ids=None if asked is None else frozenset(runs[at].id for at in asked),
        reduction=models.MetricReduction.SAMPLED,
        sample_size=size,
        steps=steps,
    ).to_frame()

    at = {run.id: index for index, run in enumerate(runs)}
    got = {
        (at[row["run_id"]], key, row["step"]): row[key]
        for row in frame.to_dict("records")
        for key in ("loss", "acc")
        if key in row and not pd.isna(row[key])
    }
    assert got == pytest.approx(_sampled(writes, None if asked is None else asked - {2}, read))


def test_a_sample_too_small_to_make_is_refused(store: SQLLiteStore, experiment_id: int) -> None:
    """A sample of one value could never be made of a series on both sides of step 1: it is refused, not sought forever."""
    with pytest.raises(ValidationError):
        store.fetch_metrics(
            experiment_id,
            run_ids=None,
            reduction=models.MetricReduction.SAMPLED,
            sample_size=models.MIN_SAMPLE_SIZE - 1,
        )
