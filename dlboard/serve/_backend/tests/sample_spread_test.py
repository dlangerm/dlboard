"""
`fetch_sample_spreads`: a metric's samples, over the cells of a run, from the summaries its values were logged
with.
"""

from __future__ import annotations

import math
import uuid
from typing import TYPE_CHECKING

import pandas as pd
import pendulum
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard import models
from dlboard.conftest import EVERY_STORE_BACKEND, StoreBackend
from dlboard.plugins.charts.sample_spread import SampleSpreadChart, SampleSpreadSettings

if TYPE_CHECKING:
    from dlboard.plugins.data_stores.sqlite import SQLLiteStore

_TS = pendulum.datetime(2026, 1, 1, tz="UTC")
_KEY = "system/hw.gpu.utilization/gpu0"


@pytest.fixture(params=EVERY_STORE_BACKEND)
def store_backend(request: pytest.FixtureRequest) -> StoreBackend:
    return request.param


def _window(run: models.Run, step: int, samples: list[float], *, minute: int = 0) -> models.LoggedMetrics:
    """What a client logs of a window of `samples`: their mean, and their summary beside it."""
    return models.LoggedMetrics(
        metrics={_KEY: sum(samples) / len(samples)},
        summaries={_KEY: models.SampleSummary.of(samples)} if len(samples) > 1 else {},
        step=step,
        experiment_id=run.experiment_id,
        run_id=run.id,
        timestamp_utc=_TS.add(minutes=minute),
    )


def _spread(store: SQLLiteStore, run: models.Run, grid: int = 200) -> list[models.SeriesBand]:
    read = models.SampleSpreadRead(frozenset({_KEY}), frozenset({run.id}), grid)
    [bands] = store.fetch_sample_spreads(run.experiment_id, [read])
    return bands


def _of(run: models.Run, step: int, samples: list[float]) -> models.SeriesBand:
    """The spread of `samples` by its definition: the nearest ranks of all of them, sorted."""
    ordered = sorted(samples)
    p25, median, p75 = (ordered[math.ceil(share * len(ordered)) - 1] for share in (0.25, 0.5, 0.75))
    mean = sum(ordered) / len(ordered)
    return models.SeriesBand(
        run.id,
        _KEY,
        step,
        len(ordered),
        ordered[0],
        p25,
        median,
        p75,
        ordered[-1],
        mean,
        "",
        "",
    )


@settings(max_examples=25, suppress_health_check=[HealthCheck.function_scoped_fixture], deadline=None)
@given(
    st.lists(
        st.tuples(st.integers(0, 12), st.lists(st.integers(0, 8).map(float), min_size=1, max_size=6)),
        min_size=1,
        max_size=10,
    ),
    st.integers(2, 6),
)
def test_a_cells_spread_is_that_of_every_sample_taken_in_it(
    store: SQLLiteStore, windows: list[tuple[int, list[float]]], grid: int
) -> None:
    """However many windows fell in it, at one step or several, and whether each had one sample or many."""
    project = store.create_project(models.NewProject(name=str(uuid.uuid4()), description=""))
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id))
    run = store.create_run(models.NewRun(experiment_id=experiment.id))
    store.log_metrics(_window(run, step, samples, minute=i) for i, (step, samples) in enumerate(windows))

    bands = _spread(store, run, grid)

    ends = [band.step for band in bands]
    assert len(bands) <= grid
    assert ends == sorted(set(ends))
    after = -1
    for band in bands:
        expected = _of(
            run, band.step, [s for step, held in windows if after < step <= band.step for s in held]
        )
        assert band._replace(mean=0) == expected._replace(mean=0)
        assert math.isclose(band.mean, expected.mean)
        after = band.step
    assert after == max(step for step, _ in windows)


def test_a_window_sent_again_is_counted_once(store: SQLLiteStore, experiment_id: int) -> None:
    """
    A batch whose answer was lost is sent again: the same step and time, unlike another window at that step.
    """
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    window = _window(run, 5, [1.0, 2.0, 3.0])
    store.log_metrics([window, window, _window(run, 5, [4.0, 5.0], minute=5)])

    assert _spread(store, run) == [_of(run, 5, [1.0, 2.0, 3.0, 4.0, 5.0])]


def test_a_logged_mean_is_a_metric_like_any_other(store: SQLLiteStore, experiment_id: int) -> None:
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    window = _window(run, 5, [1.0, 2.0, 6.0])
    store.log_metrics([window])

    assert (
        store.metric_series(experiment_id, run_id=run.id, key=_KEY, after=None, limit=10)[0].summary
        == (window.summaries[_KEY])
    )
    assert store.fetch_metrics(experiment_id, run_ids=None).latest_per_run() == {run.id: {_KEY: 3.0}}


def test_a_deleted_run_a_value_that_is_no_number_and_no_key_are_no_spread(
    store: SQLLiteStore, experiment_id: int, admin: models.User
) -> None:
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    store.log_metrics([_window(run, 1, [math.nan])])
    assert _spread(store, run) == []

    store.log_metrics([_window(run, 1, [1.0, 2.0], minute=1)])
    assert len(_spread(store, run)) == 1
    assert store.fetch_sample_spreads(
        experiment_id, [models.SampleSpreadRead(frozenset(), frozenset({run.id}), 4)]
    ) == [[]]

    store.delete_run(run.id, admin)
    assert _spread(store, run) == []


@pytest.mark.parametrize("samples_each", [pytest.param(1, id="plain"), pytest.param(3, id="windows")])
def test_of_runs_with_more_values_than_are_read_together_the_newest_are_read_whole(
    store: SQLLiteStore, experiment_id: int, monkeypatch: pytest.MonkeyPatch, samples_each: int
) -> None:
    """Each other has a band of no samples, for the chart to say it is left out; a short run is read whatever its age."""
    many, few = 2 * models.DEFAULT_SLICES + 1, 5
    monkeypatch.setenv("DLBOARD_MAX_METRIC_VALUES", str(2 * many))
    held = [1.0, 2.0, 3.0][:samples_each]
    logged = {
        store.create_run(models.NewRun(experiment_id=experiment_id)): values
        for values in (few, many, many, many)
    }
    store.log_metrics(_window(run, step, held) for run, values in logged.items() for step in range(values))
    short, oldest, *newest = (run.id for run in logged)

    [bands] = store.fetch_sample_spreads(
        experiment_id, [models.SampleSpreadRead(frozenset({_KEY}), frozenset(run.id for run in logged), 200)]
    )

    counted = {run.id: sum(band.count for band in bands if band.run_id == run.id) for run in logged}
    assert counted == {short: few * samples_each, oldest: 0, **dict.fromkeys(newest, many * samples_each)}
    assert [band.step for band in bands if band.run_id == oldest] == [0]


def test_a_chart_of_it_names_the_runs_it_leaves_out() -> None:
    settings = SampleSpreadSettings(metrics=[_KEY])
    run = models.Run(id=1, experiment_id=1, name="drawn", created_at=_TS)
    [request] = SampleSpreadChart.data_request(settings).spreads
    bands = [_of(run, 0, [1.0, 2.0]), models.SeriesBand.unread(2, _KEY, 0)]
    frame = pd.DataFrame(
        {
            "run_id": [1, 2],
            "step": 0,
            request.column: [(band,) for band in bands],
            models.RUN_NAME_COLUMN: ["drawn", "left out"],
        }
    )

    drawn = str(SampleSpreadChart.render(settings, frame))

    assert "1 of 2 runs not drawn" in drawn
    assert "Show fewer runs to see the others: left out" in drawn
    assert "2 samples in 1 points" in drawn
