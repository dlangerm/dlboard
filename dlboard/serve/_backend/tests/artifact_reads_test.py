"""
What `artifact_ends` and `fetch_artifacts_at` say of an experiment's artifacts is what
reading every one of them does.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard import models
from dlboard.conftest import EVERY_STORE_BACKEND, StoreBackend
from dlboard.serve._backend import _sql_store_base

if TYPE_CHECKING:
    from dlboard.plugins.data_stores.sqlite import SQLLiteStore


@pytest.fixture(params=EVERY_STORE_BACKEND)
def store_backend(request: pytest.FixtureRequest) -> StoreBackend:
    return request.param


_LOGGED = st.lists(
    st.tuples(
        st.integers(0, 2),  # the run, the last of which is deleted
        st.sampled_from(["f/a", "f/b", "F/a", "g"]),
        st.none() | st.integers(0, 3),
        st.booleans(),  # whether it is deleted
    ),
    max_size=8,
)


def _logged_to(
    store: SQLLiteStore, logged: list[tuple[int, str, int | None, bool]]
) -> tuple[models.ExperimentId, list[models.RunId]]:
    """An experiment of its own that `logged` was logged to, and its runs."""
    admin = store.get_or_create_user(models.Principal.unverified("admin"))
    project = store.create_project(models.NewProject(name="p", description=""))
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id)).id
    runs = [store.create_run(models.NewRun(experiment_id=experiment)).id for _ in range(3)]
    store.log_artifact_refs(
        models.Artifact(
            key=key,
            fname="a",
            ref=f"r://{at}",
            step=step,
            run_id=runs[run],
            experiment_id=experiment,
            tags={"n": 1},
        )
        for at, (run, key, step, _) in enumerate(logged)
    )
    gone = {f"r://{at}" for at, (*_, deleted) in enumerate(logged) if deleted}
    for artifact in list(store.fetch_artifacts(experiment, run_ids=None)):
        if artifact.ref in gone and artifact.id is not None:
            store.delete_artifact(artifact.id, admin)
    store.delete_run(runs[2], admin)
    return experiment, runs


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    logged=_LOGGED,
    keys=st.frozensets(st.sampled_from(["f/a", "g", "none"])),
    key_prefixes=st.frozensets(st.sampled_from(["f/", "x"])),
)
def test_the_ends_are_those_of_the_artifacts_read_whole(
    store: SQLLiteStore,
    logged: list[tuple[int, str, int | None, bool]],
    keys: frozenset[str],
    key_prefixes: frozenset[str],
) -> None:
    experiment, runs = _logged_to(store, logged)
    whole = [
        a
        for a in store.fetch_artifacts(experiment, keys=keys, key_prefixes=key_prefixes, run_ids=None)
        if a.step is not None
    ]

    ends = store.artifact_ends(experiment, keys=keys, key_prefixes=key_prefixes, run_ids=frozenset(runs))

    steps: dict[tuple[int, str], list[int]] = {}
    for a in whole:
        steps.setdefault((a.run_id, a.key), []).append(a.step or 0)
    assert ends == {series: models.StepRange(min(of), max(of)) for series, of in steps.items()}


_READ = st.builds(
    models.ArtifactRead,
    keys=st.frozensets(st.sampled_from(["f/a", "g", "none"])),
    key_prefixes=st.frozensets(st.sampled_from(["f/", "x"])),
    steps=st.dictionaries(st.integers(0, 1), st.frozensets(st.integers(0, 3))),
)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(logged=_LOGGED, asked=st.lists(_READ, max_size=3))
def test_each_of_several_reads_at_some_steps_is_handed_its_own_keys_at_each_runs_own_steps(
    store: SQLLiteStore,
    monkeypatch: pytest.MonkeyPatch,
    logged: list[tuple[int, str, int | None, bool]],
    asked: list[models.ArtifactRead],
) -> None:
    """However many statements their steps take."""
    monkeypatch.setattr(_sql_store_base, "_STEPS_AT_ONCE", 3)
    experiment, runs = _logged_to(store, logged)
    reads = [read._replace(steps={runs[run]: steps for run, steps in read.steps.items()}) for read in asked]

    found = store.fetch_artifacts_at(experiment, reads)

    whole = sorted(
        store.fetch_artifacts(experiment, run_ids=None), key=lambda a: (a.run_id, a.step or 0, a.id or 0)
    )
    assert [[a.id for a in artifacts] for artifacts in found] == [
        [
            a.id
            for a in whole
            if (a.key in read.keys or a.key.startswith(tuple(read.key_prefixes)))
            and a.step in read.steps.get(a.run_id, ())
        ]
        for read in reads
    ]
