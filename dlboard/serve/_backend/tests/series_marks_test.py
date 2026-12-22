"""`metric_series_marks`: what says a series was logged to without reading it, however it was logged to."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pendulum
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard import models
from dlboard.conftest import EVERY_STORE_BACKEND, StoreBackend

if TYPE_CHECKING:
    from dlboard.plugins.data_stores.sqlite import SQLLiteStore

_KEYS = frozenset({"loss", "acc"})


@pytest.fixture(params=EVERY_STORE_BACKEND)
def store_backend(request: pytest.FixtureRequest) -> StoreBackend:
    return request.param


def _log(store: SQLLiteStore, run: models.Run, batch: list[tuple[str, int]]) -> None:
    store.log_metrics(
        models.LoggedMetrics(
            metrics={key: 1.0},
            step=step,
            experiment_id=run.experiment_id,
            run_id=run.id,
            timestamp_utc=pendulum.datetime(2026, 1, 1),
        )
        for key, step in batch
    )


_BATCHES = st.lists(
    st.lists(st.tuples(st.sampled_from(sorted(_KEYS)), st.integers(0, 4)), min_size=1, max_size=3), max_size=6
)


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(batches=_BATCHES)
def test_every_batch_moves_the_mark_of_each_series_it_logs_to_and_only_one_behind_them_counts_a_rewrite(
    store: SQLLiteStore, batches: list[list[tuple[str, int]]]
) -> None:
    project = store.create_project(models.NewProject(name="p", description=""))
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id))
    run = store.create_run(models.NewRun(experiment_id=experiment.id))
    last: dict[str, int] = {}
    rewrites = 0
    marks = {m.key: m for m in store.metric_series_marks(experiment.id, _KEYS, run_ids=None)}
    assert marks == {}
    for batch in batches:
        _log(store, run, batch)
        reached = {key: max(step for of, step in batch if of == key) for key, _ in batch}
        rewrites += any(step < last.get(key, step) for key, step in reached.items())
        last |= {key: max(step, last.get(key, step)) for key, step in reached.items()}
        now = {m.key: m for m in store.metric_series_marks(experiment.id, _KEYS, run_ids=frozenset({run.id}))}
        assert now.keys() == last.keys()
        assert all(now[key] != marks.get(key) for key, _ in batch)
        assert {mark.rewrites for mark in now.values()} == {rewrites}
        marks = now


def test_only_the_live_runs_and_the_keys_asked_for_have_marks(
    store: SQLLiteStore, experiment_id: int
) -> None:
    kept, unasked, deleted = (store.create_run(models.NewRun(experiment_id=experiment_id)) for _ in range(3))
    for run in (kept, unasked, deleted):
        _log(store, run, [("loss", 0), ("acc", 0), ("other", 0)])
    store.delete_run(deleted.id, store.get_or_create_user(models.Principal.unverified("admin")))

    marks = store.metric_series_marks(experiment_id, _KEYS, run_ids=frozenset({kept.id, deleted.id}))

    assert {(mark.run_id, mark.key) for mark in marks} == {(kept.id, key) for key in _KEYS}
    assert store.metric_series_marks(experiment_id, frozenset(), run_ids=None) == []
