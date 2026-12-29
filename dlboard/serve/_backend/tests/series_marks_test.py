"""
`series_marks` and `artifact_family_marks`: what says a series was logged to without reading it, however it
was.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, assert_never

import pendulum
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard import models
from dlboard.conftest import EVERY_STORE_BACKEND, StoreBackend
from dlboard.serve._backend._series_marks import SeriesKind

if TYPE_CHECKING:
    from dlboard.plugins.data_stores.sqlite import SQLLiteStore
    from dlboard.serve._backend._series_marks import FamilyMark, SeriesMark

_KEYS = frozenset({"f/loss", "f/acc"})


@pytest.fixture(params=EVERY_STORE_BACKEND)
def store_backend(request: pytest.FixtureRequest) -> StoreBackend:
    return request.param


def _log(store: SQLLiteStore, run: models.Run, kind: SeriesKind, batch: list[tuple[str, int]]) -> None:
    of_run = {"experiment_id": run.experiment_id, "run_id": run.id}
    entry = {**of_run, "timestamp_utc": pendulum.datetime(2026, 1, 1)}
    match kind:
        case SeriesKind.METRICS:
            store.log_metrics(
                models.LoggedMetrics(metrics={key: 1.0}, step=step, **entry) for key, step in batch
            )
        case SeriesKind.HISTOGRAMS:
            histogram = models.Histogram(edges=[0.0, 1.0], counts=[1])
            store.log_metrics(
                models.LoggedMetrics(metrics={}, histograms={key: histogram}, step=step, **entry)
                for key, step in batch
            )
        case SeriesKind.ARTIFACTS:
            store.log_artifact_refs(
                models.Artifact(key=key, fname="a", ref=f"r://{key}/{step}", step=step, **of_run)
                for key, step in batch
            )
        case _:
            assert_never(kind)


_BATCHES = st.lists(
    st.lists(st.tuples(st.sampled_from(sorted(_KEYS)), st.integers(0, 4)), min_size=1, max_size=3), max_size=6
)


def _family(
    store: SQLLiteStore, experiment_id: models.ExperimentId, *, run_ids: frozenset[models.RunId] | None
) -> list[FamilyMark]:
    return store.artifact_family_marks(experiment_id, frozenset({"f/"}), run_ids=run_ids)["f/"]


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(kind=st.sampled_from(SeriesKind), batches=_BATCHES)
def test_every_batch_moves_the_mark_of_each_series_it_logs_to_and_only_one_behind_them_counts_a_rewrite(
    store: SQLLiteStore, kind: SeriesKind, batches: list[list[tuple[str, int]]]
) -> None:
    project = store.create_project(models.NewProject(name="p", description=""))
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id))
    run = store.create_run(models.NewRun(experiment_id=experiment.id))
    last: dict[str, int] = {}
    rewrites = 0
    marks = {m.key: m for m in store.series_marks(experiment.id, kind, _KEYS, run_ids=None)}
    family = _family(store, experiment.id, run_ids=None)
    assert marks == {}
    assert family == []
    for batch in batches:
        _log(store, run, kind, batch)
        reached = {key: max(step for of, step in batch if of == key) for key, _ in batch}
        rewrites += any(step < last.get(key, step) for key, step in reached.items())
        last |= {key: max(step, last.get(key, step)) for key, step in reached.items()}
        now = {m.key: m for m in store.series_marks(experiment.id, kind, _KEYS, run_ids=frozenset({run.id}))}
        assert now.keys() == last.keys()
        assert all(now[key] != marks.get(key) for key, _ in batch)
        assert {mark.rewrites for mark in now.values()} == {rewrites}
        marks, before = now, family
        family = _family(store, experiment.id, run_ids=frozenset({run.id}))
        assert (family != before) is (kind is SeriesKind.ARTIFACTS)


@pytest.mark.parametrize("kind", SeriesKind)
def test_only_the_live_runs_and_the_keys_asked_for_have_marks(
    store: SQLLiteStore, experiment_id: models.ExperimentId, kind: SeriesKind
) -> None:
    kept, unasked, deleted = (store.create_run(models.NewRun(experiment_id=experiment_id)) for _ in range(3))
    for run in (kept, unasked, deleted):
        _log(store, run, kind, [(key, 0) for key in (*_KEYS, "other")])
    store.delete_run(deleted.id, store.get_or_create_user(models.Principal.unverified("admin")))
    asked = frozenset({kept.id, deleted.id})

    marks = store.series_marks(experiment_id, kind, _KEYS, run_ids=asked)

    assert {(mark.run_id, mark.key) for mark in marks} == {(kept.id, key) for key in _KEYS}
    assert store.series_marks(experiment_id, kind, frozenset(), run_ids=None) == []
    if kind is SeriesKind.ARTIFACTS:
        families = store.artifact_family_marks(experiment_id, frozenset({"f/", "o", "f/%"}), run_ids=asked)
        counted = {of: [(mark.run_id, mark.logged) for mark in marks] for of, marks in families.items()}
        assert counted == {"f/": [(kept.id, len(_KEYS))], "o": [(kept.id, 1)], "f/%": []}


def test_an_artifact_deleted_or_restored_moves_the_marks_of_its_run(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    """Even one that is not its series' newest, which nothing else would tell a page of."""
    admin = store.get_or_create_user(models.Principal.unverified("admin"))
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    _log(store, run, SeriesKind.ARTIFACTS, [("f/loss", step) for step in range(3)])
    first = next(a.id for a in store.fetch_artifacts(experiment_id, run_ids=None) if a.step == 0)
    assert first is not None

    def marks() -> tuple[list[SeriesMark], list[FamilyMark]]:
        return (
            store.series_marks(experiment_id, SeriesKind.ARTIFACTS, _KEYS, run_ids=None),
            _family(store, experiment_id, run_ids=None),
        )

    logged = marks()
    store.delete_artifact(first, admin)
    deleted = marks()
    store.restore_artifact(first, admin)
    restored = marks()

    for of_kind in zip(logged, deleted, restored, strict=True):
        assert of_kind[0] != of_kind[1] != of_kind[2] != of_kind[0]
