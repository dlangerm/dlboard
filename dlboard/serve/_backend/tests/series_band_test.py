"""
`fetch_series_bands`: across groups of keys, the spread of their values over the cells of a run, on a grid of
steps.
"""

from __future__ import annotations

import math
import uuid
from typing import TYPE_CHECKING

import pendulum
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard import models
from dlboard.conftest import EVERY_STORE_BACKEND, StoreBackend
from dlboard.serve._backend._sql_store_base import _grid_cells

if TYPE_CHECKING:
    from collections.abc import Mapping

    from dlboard.plugins.data_stores.sqlite import SQLLiteStore

_TS = pendulum.datetime(2026, 1, 1, tz="UTC")


@pytest.fixture(params=EVERY_STORE_BACKEND)
def store_backend(request: pytest.FixtureRequest) -> StoreBackend:
    return request.param


def _log(
    store: SQLLiteStore, run: models.Run, step: int, metrics: Mapping[str, float], *, minute: int = 0
) -> None:
    store.log_metrics(
        [
            models.LoggedMetrics(
                metrics=dict(metrics),
                step=step,
                experiment_id=run.experiment_id,
                run_id=run.id,
                timestamp_utc=_TS.add(minutes=minute),
            )
        ]
    )


def _bands(
    store: SQLLiteStore,
    experiment_id: models.ExperimentId,
    groups: dict[str, str],
    grid: int,
    *,
    every_value: bool = False,
) -> list[models.SeriesBand]:
    """One chart's bands, over every run."""
    runs = frozenset(run.id for run in store.get_runs(experiment_id, run_ids=None))
    [bands] = store.fetch_series_bands(
        experiment_id, [models.SeriesBandRead(groups, runs, grid, every_value)]
    )
    return bands


def _band(
    store: SQLLiteStore, experiment_id: models.ExperimentId, keys: set[str], grid: int, *, group: str = ""
) -> list[models.SeriesBand]:
    return _bands(store, experiment_id, dict.fromkeys(keys, group), grid)


def _run(store: SQLLiteStore, experiment_id: models.ExperimentId) -> models.Run:
    return store.create_run(models.NewRun(experiment_id=experiment_id))


def test_the_band_of_five_keys_is_their_nearest_ranks_and_says_which_keys_the_extremes_are(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    run = _run(store, experiment_id)
    _log(store, run, 0, {f"k{value}": float(value) for value in range(1, 6)})

    assert _band(store, experiment_id, {f"k{value}" for value in range(1, 6)}, grid=8) == [
        models.SeriesBand(run.id, "", 0, 5, 1.0, 2.0, 3.0, 4.0, 5.0, 3.0, "k1", "k5")
    ]


def test_a_cell_counts_only_the_keys_that_logged_a_number_in_it(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    run = _run(store, experiment_id)
    _log(store, run, 0, {"a": 1.0, "b": 3.0, "c": math.nan})
    _log(store, run, 1, {"d": 7.0})

    assert _band(store, experiment_id, {"a", "b", "c", "d"}, grid=8) == [
        models.SeriesBand(run.id, "", 0, 2, 1.0, 1.0, 1.0, 3.0, 3.0, 2.0, "a", "b"),
        models.SeriesBand(run.id, "", 1, 1, 7.0, 7.0, 7.0, 7.0, 7.0, 7.0, "d", "d"),
    ]


def test_a_step_logged_twice_counts_its_newest_write(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    run = _run(store, experiment_id)
    _log(store, run, 0, {"a": 10.0, "b": 5.0})
    _log(store, run, 0, {"a": 20.0})

    assert _band(store, experiment_id, {"a", "b"}, grid=8) == [
        models.SeriesBand(run.id, "", 0, 2, 5.0, 5.0, 5.0, 20.0, 20.0, 12.5, "b", "a")
    ]


def test_a_newest_write_that_is_not_a_number_leaves_that_key_with_no_value_there(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    run = _run(store, experiment_id)
    _log(store, run, 0, {"a": 1.0, "b": 4.0})
    _log(store, run, 0, {"a": math.nan})

    assert _band(store, experiment_id, {"a", "b"}, grid=8) == [
        models.SeriesBand(run.id, "", 0, 1, 4.0, 4.0, 4.0, 4.0, 4.0, 4.0, "b", "b")
    ]


@pytest.mark.parametrize(
    ("first", "last", "grid", "cells"),
    [
        pytest.param(0, 9, 10, [(i - 1, i) for i in range(10)], id="every-step-fits"),
        pytest.param(0, 9, 4, [(-1, 0), (0, 4), (4, 8), (8, 9)], id="a-stride-of-four-then-the-last-step"),
        pytest.param(
            0, 50, 32, [(i - 2, i) if i else (-1, 0) for i in range(0, 51, 2)], id="a-stride-of-two"
        ),
        pytest.param(
            1000, 1009, 4, [(999, 1000), (1000, 1004), (1004, 1008), (1008, 1009)], id="a-late-start"
        ),
    ],
)
def test_the_grid_runs_end_to_end_from_the_first_step_to_the_last_and_is_as_fine_as_the_cap_allows(
    first: int, last: int, grid: int, cells: list[tuple[int, int]]
) -> None:
    assert _grid_cells(first, last, grid) == cells


def test_a_run_that_logs_every_fifty_steps_has_a_band_wherever_it_logged(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    """Lightning logs every `log_every_n_steps`; a grid that probed exact steps would find almost none of them."""
    run = _run(store, experiment_id)
    for step in range(49, 5000, 50):
        _log(store, run, step, {"a": float(step), "b": float(step + 1)})

    band = _band(store, experiment_id, {"a", "b"}, grid=32)

    assert len(band) == 21  # a cell of 256 steps every time, and the last step ending the 21st
    assert {b.count for b in band} == {2}
    assert band[-1].step == 4999
    assert band[-1].minimum == 4999.0


def test_a_cell_takes_each_keys_newest_step_in_it(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    run = _run(store, experiment_id)
    for step in range(5):
        _log(store, run, step, {"a": float(step)})

    assert [(b.step, b.minimum) for b in _band(store, experiment_id, {"a"}, grid=2)] == [(0, 0.0), (4, 4.0)]


def test_the_grid_starts_where_the_keys_first_logged(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    run = _run(store, experiment_id)
    for step in (1000, 1001, 1002):
        _log(store, run, step, {"a": float(step)})

    assert [b.step for b in _band(store, experiment_id, {"a"}, grid=8)] == [1000, 1001, 1002]


def test_each_run_is_banded_apart(store: SQLLiteStore, experiment_id: models.ExperimentId) -> None:
    first, second = _run(store, experiment_id), _run(store, experiment_id)
    _log(store, first, 0, {"a": 1.0})
    _log(store, second, 0, {"a": 9.0})

    assert _band(store, experiment_id, {"a"}, grid=8) == [
        models.SeriesBand(first.id, "", 0, 1, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, "a", "a"),
        models.SeriesBand(second.id, "", 0, 1, 9.0, 9.0, 9.0, 9.0, 9.0, 9.0, "a", "a"),
    ]


def test_each_group_is_banded_apart_in_the_one_read(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    run = _run(store, experiment_id)
    _log(
        store,
        run,
        0,
        {"acc/1/dog": 1.0, "acc/2/dog": 3.0, "acc/1/cat": 10.0, "acc/2/cat": 30.0, "loss": 99.0},
    )

    bands = _bands(
        store,
        experiment_id,
        {"acc/1/dog": "dog", "acc/2/dog": "dog", "acc/1/cat": "cat", "acc/2/cat": "cat"},
        8,
    )

    assert bands == [
        models.SeriesBand(run.id, "cat", 0, 2, 10.0, 10.0, 10.0, 30.0, 30.0, 20.0, "acc/1/cat", "acc/2/cat"),
        models.SeriesBand(run.id, "dog", 0, 2, 1.0, 1.0, 1.0, 3.0, 3.0, 2.0, "acc/1/dog", "acc/2/dog"),
    ]


def test_a_key_with_quotes_and_percents_in_its_name_is_read_like_any_other(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    run = _run(store, experiment_id)
    awkward = 'it\'s 100%: \\:x \\ "done" ? %s :named'
    _log(store, run, 0, {awkward: 2.0})

    assert [(b.minimum_key, b.maximum_key) for b in _band(store, experiment_id, {awkward}, grid=8)] == [
        (awkward, awkward)
    ]


@settings(max_examples=25, suppress_health_check=[HealthCheck.function_scoped_fixture], deadline=None)
@given(
    st.lists(
        st.tuples(st.sampled_from("ab"), st.integers(0, 12), st.integers(0, 8).map(float)),
        min_size=1,
        max_size=10,
    ),
    st.integers(2, 6),
)
def test_a_band_of_every_value_is_of_all_that_was_logged_in_each_cell(
    store: SQLLiteStore, logged: list[tuple[str, int, float]], grid: int
) -> None:
    """However many fell in it, at one step or several: so its lowest and highest are the run's own."""
    project = store.create_project(models.NewProject(name=str(uuid.uuid4()), description=""))
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id))
    run = _run(store, experiment.id)
    for minute, (key, step, value) in enumerate(logged):
        _log(store, run, step, {key: value}, minute=minute)

    bands = _bands(store, experiment.id, {"a": "", "b": ""}, grid, every_value=True)

    assert len(bands) <= grid
    after = -1
    for band in bands:
        held = sorted((value, key) for key, step, value in logged if after < step <= band.step)
        ranks = [0, *(math.ceil(len(held) * share) - 1 for share in (0.25, 0.5, 0.75)), -1]
        assert [band.minimum, band.p25, band.median, band.p75, band.maximum] == [held[at][0] for at in ranks]
        assert (band.count, band.minimum_key, band.maximum_key) == (len(held), held[0][1], held[-1][1])
        assert math.isclose(band.mean, sum(value for value, _ in held) / len(held))
        after = band.step
    assert after == max(step for _, step, _ in logged)


def test_a_value_sent_again_is_counted_once_and_one_that_is_no_number_not_at_all(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    """A batch whose answer was lost is sent again: the same step and time, unlike another value at that step."""
    run = _run(store, experiment_id)
    for minute, value in ((0, 1.0), (0, 1.0), (1, 1.0), (2, math.nan)):
        _log(store, run, 5, {"a": value}, minute=minute)

    [band] = _bands(store, experiment_id, {"a": ""}, 8, every_value=True)

    assert band.count == 2


def test_of_runs_with_more_values_than_are_read_together_the_newest_are_read_whole(
    store: SQLLiteStore, experiment_id: models.ExperimentId, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each other has a band of no values, for the chart to say it is left out; a short run is read whatever its age."""
    many, few = 2 * models.DEFAULT_SLICES + 1, 5
    monkeypatch.setenv("DLBOARD_MAX_METRIC_VALUES", str(2 * many))
    logged = {_run(store, experiment_id).id: values for values in (few, many, many, many)}
    store.log_metrics(
        models.LoggedMetrics(
            metrics={"a": 1.0}, step=step, experiment_id=experiment_id, run_id=run, timestamp_utc=_TS
        )
        for run, values in logged.items()
        for step in range(values)
    )
    short, oldest, *newest = logged
    runs = frozenset(logged)

    bands, newest_write = store.fetch_series_bands(
        experiment_id,
        [models.SeriesBandRead({"a": ""}, runs, 32, every) for every in (True, False)],
    )

    counted = {run: sum(band.count for band in bands if band.run_id == run) for run in logged}
    assert counted == {short: few, oldest: 0, **dict.fromkeys(newest, many)}
    assert [band.step for band in bands if band.run_id == oldest] == [0]
    # A band of each metric's newest value reads no more of a long run than of a short one: it leaves none out.
    assert {band.run_id for band in newest_write if band.count} == runs
