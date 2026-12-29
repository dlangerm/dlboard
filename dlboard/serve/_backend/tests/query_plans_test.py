"""Every experiment-scoped read of a table is answered by seeking into an index, not by scanning."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pendulum
import pytest
import sqlalchemy as sa

from dlboard import models
from dlboard.conftest import Statement, StoreBackend, recorded_statements
from dlboard.models import MetricReduction, StepRange
from dlboard.serve._backend._series_marks import SeriesKind
from dlboard.serve._custodian import NewWorkItem

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from dlboard.plugins.data_stores.postgres import PostgresSettings, PostgresStore

pytestmark = pytest.mark.postgres

_RUN = frozenset({models.RunId(1)})
_RUNS = frozenset({models.RunId(1), models.RunId(2)})
_SEEKS: dict[str, str | tuple[str, ...]] = {
    "UnderlyingMetricTableEntry": "(experiment_id, key, run_id, step)",
    "UnderlyingHistogramTableEntry": "(experiment_id, key, run_id, step)",
    "Artifact": "(experiment_id, key, run_id, step)",
    "HyperParams": "(experiment_id, run_id)",
    "RunContext": ("(experiment_id, run_id)", "(run_id)"),
    "Run": (
        "(experiment_id, created_at)",
        "(experiment_id, created_at) WHERE (deleted_at IS NULL)",
        "(experiment_id) WHERE (kept_at IS NOT NULL)",
    ),
    "RunPin": ("(experiment_id, pinned_at)", "(run_id, pinned_by, color)"),
    "ComparisonRun": "(page_id, run_id)",
    "Tag": "(project_id, name)",
    "RunTag": ("(run_id, tag_id)", "(tag_id, experiment_id)"),
    "Experiment": "(project_id, created_at) WHERE (deleted_at IS NULL)",
}
"""What each table an experiment page reads is sought by: the index that leads with the experiment (or the key, `id`)."""
_BY_RUN = frozenset(
    {"UnderlyingMetricTableEntry", "UnderlyingHistogramTableEntry", "Artifact", "ComparisonRun"}
)
"""The tables that deleting a run reaches by its `run_id`: the per-step ones, and the comparisons it is a member of."""
_COUNTED_BY_PAGE = "(page_id, run_id)"
"""How a comparison's members are also reached when a run is purged: the audit log counts them under the pages the run owns, too."""
_READS: dict[str, Callable[[PostgresStore, models.ExperimentId], object]] = {
    "summarize_metric_keys": lambda s, e: s.summarize_metric_keys(e),
    "summarize_metric_steps": lambda s, e: s.summarize_metric_steps(e, frozenset({"loss"})),
    "series_marks, of metrics": lambda s, e: s.series_marks(
        e, SeriesKind.METRICS, frozenset({"loss"}), run_ids=None
    ),
    "series_marks, of histograms": lambda s, e: s.series_marks(
        e, SeriesKind.HISTOGRAMS, frozenset({"grad"}), run_ids=None
    ),
    "series_marks, of artifacts": lambda s, e: s.series_marks(
        e, SeriesKind.ARTIFACTS, frozenset({"img"}), run_ids=None
    ),
    "artifact_family_marks": lambda s, e: s.artifact_family_marks(e, frozenset({"im", "grad"}), run_ids=None),
    "fetch_series_bands": lambda s, e: s.fetch_series_bands(
        e, [models.SeriesBandRead({"loss": ""}, _RUN, 4)]
    ),
    "fetch_series_bands, every value": lambda s, e: s.fetch_series_bands(
        e, [models.SeriesBandRead({"loss": ""}, _RUN, 4, every_value=True)]
    ),
    "summarize_histogram_keys": lambda s, e: s.summarize_histogram_keys(e),
    "summarize_artifact_keys": lambda s, e: s.summarize_artifact_keys(e),
    "fetch_metrics, latest": lambda s, e: s.fetch_metrics(e, reduction=MetricReduction.LATEST, run_ids=None),
    "fetch_metrics, first": lambda s, e: s.fetch_metrics(e, reduction=MetricReduction.FIRST, run_ids=None),
    "fetch_metrics, mean": lambda s, e: s.fetch_metrics(e, reduction=MetricReduction.MEAN, run_ids=None),
    "fetch_metrics": lambda s, e: s.fetch_metrics(e, run_ids=None),
    "fetch_metrics, some keys": lambda s, e: s.fetch_metrics(e, keys=frozenset({"loss"}), run_ids=None),
    "fetch_histograms": lambda s, e: s.fetch_histograms(e, runs={"grad": _RUN}, max_steps=10),
    "fetch_artifacts": lambda s, e: list(s.fetch_artifacts(e, run_ids=None)),
    "fetch_artifacts, a window": lambda s, e: list(
        s.fetch_artifacts(e, keys=frozenset({"img"}), run_ids=None, steps=StepRange(0, 50))
    ),
    "fetch_artifacts, a set of steps": lambda s, e: list(
        s.fetch_artifacts(e, keys=frozenset({"img"}), run_ids=None, steps=frozenset({0, 8, 16, 49}))
    ),
    "fetch_artifacts, a family of keys": lambda s, e: list(
        s.fetch_artifacts(e, key_prefixes=frozenset({"im"}), run_ids=None)
    ),
    "artifact_ends": lambda s, e: s.artifact_ends(e, keys=frozenset({"img"}), run_ids=None),
    "artifact_ends, of a family of keys": lambda s, e: s.artifact_ends(
        e, key_prefixes=frozenset({"im"}), run_ids=None
    ),
    "fetch_artifacts_at": lambda s, e: s.fetch_artifacts_at(
        e, [models.ArtifactRead(frozenset({"img"}), frozenset({"im"}), {models.RunId(1): {0, 8, 16, 49}})]
    ),
    "artifact_steps": lambda s, e: s.artifact_steps(e, keys=frozenset({"img"}), run_ids=None),
    "get_runs, the newest": lambda s, e: list(s.get_runs(e, limit=20, run_ids=None)),
    "get_runs, every one": lambda s, e: list(s.get_runs(e, limit=None, run_ids=None)),
    "get_runs, the oldest not kept": lambda s, e: list(
        s.get_runs(e, limit=20, run_ids=None, oldest_first=True, include_kept=False)
    ),
    "get_runs, older than a time": lambda s, e: list(
        s.get_runs(e, limit=20, run_ids=None, created_before=pendulum.now("UTC"), oldest_first=True)
    ),
    "count_runs, past a cutoff": lambda s, e: s.count_runs(
        e,
        before=(pendulum.now("UTC"), 1),
        include_kept=False,
        spare_running_after=pendulum.now("UTC"),
        limit=100,
    ),
    "get_runs, tagged": lambda s, e: list(
        s.get_runs(e, limit=20, run_ids=None, tags=frozenset({"baseline"}))
    ),
    "get_runs, the page after a run": lambda s, e: list(
        s.get_runs(e, limit=20, run_ids=None, before=(pendulum.now("UTC"), 10))
    ),
    "kept_runs": lambda s, e: s.kept_runs(e, run_ids=None),
    "metric_series": lambda s, e: s.metric_series(
        e, run_id=models.RunId(1), key="loss", after=(5, 100), limit=100
    ),
    "artifact_series": lambda s, e: s.artifact_series(
        e, run_id=models.RunId(1), key="img", after=(5, 100), limit=100
    ),
    "artifact_series, of no step": lambda s, e: s.artifact_series(
        e, run_id=models.RunId(1), key="img", after=(None, 100), limit=100
    ),
    "run_tags": lambda s, e: s.run_tags(_RUNS),
    "fetch_hyperparams": lambda s, e: list(s.fetch_hyperparams(e, run_ids=None)),
    "fetch_hyperparams, some runs": lambda s, e: list(s.fetch_hyperparams(e, run_ids=_RUNS)),
    "fetch_run_contexts": lambda s, e: s.fetch_run_contexts(e, run_ids=_RUNS),
    "has_run_contexts": lambda s, e: s.has_run_contexts(e),
    "pins_of": lambda s, e: s.pins_of(e, run_ids=None),
    "pins_of, some runs": lambda s, e: s.pins_of(e, run_ids=_RUNS),
}


@pytest.fixture
def store_backend() -> StoreBackend:
    return StoreBackend.POSTGRES


def _nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


def _recorded(store: PostgresStore, action: Callable[[], object]) -> list[Statement]:
    """The statements (and their parameters) `action` sent to the database."""
    with recorded_statements(store._engine) as statements:
        action()
    return statements


def _plan(
    store: PostgresStore, settings: PostgresSettings, statement: str, parameters: dict[str, object]
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """The plan nodes of `statement` when scanning a table is forbidden, and the definitions of the schema's indexes."""
    with store._engine.connect() as conn:
        # A table this small is always cheaper to scan, so forbid scans: what is left is whether an index can serve the read.
        conn.exec_driver_sql("SET enable_seqscan = off")
        document: Any = conn.exec_driver_sql("EXPLAIN (FORMAT JSON) " + statement, parameters).scalar_one()
        definitions = conn.execute(
            sa.text("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = :schema"),
            {"schema": settings.db_schema},
        ).all()
    plan: dict[str, Any] = (json.loads(document) if isinstance(document, str) else document)[0]["Plan"]
    return list(_nodes(plan)), {str(name): str(definition) for name, definition in definitions}


def _assert_seeks(
    store: PostgresStore, settings: PostgresSettings, statement: str, parameters: dict[str, object]
) -> None:
    """`statement` scans none of `_SEEKS`' tables, and reaches each through an index that leads with its seek."""
    nodes, indexes = _plan(store, settings, statement, parameters)

    scanned = {n["Relation Name"] for n in nodes if n["Node Type"] == "Seq Scan"} & _SEEKS.keys()
    assert not scanned
    # Postgres can run a condition on an index's later column too, but it reads the whole index to: the lead column is the seek.
    # Fetching chosen rows by `id` is a seek as well.
    for index in {n["Index Name"] for n in nodes if "Index Name" in n}:
        for table, seek in _SEEKS.items():
            if f'"{table}"' in indexes[index]:
                assert indexes[index].endswith((*([seek] if isinstance(seek, str) else seek), "(id)")), index


@pytest.mark.parametrize("read", _READS)
def test_a_read_seeks_a_table_by_experiment(
    store: PostgresStore, postgres_settings: PostgresSettings, experiment_id: models.ExperimentId, read: str
) -> None:
    statement, parameters = _recorded(store, lambda: _READS[read](store, experiment_id))[-1]
    _assert_seeks(store, postgres_settings, statement, parameters)


def test_a_read_of_the_newest_runs_is_three_statements_that_each_seek_the_series_they_read(
    store: PostgresStore,
    postgres_settings: PostgresSettings,
    experiment_id: models.ExperimentId,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Which series are long, which of those fit, and every row of the runs that do."""
    monkeypatch.setattr(models, "DEFAULT_SLICES", 2)
    monkeypatch.setenv("DLBOARD_MAX_METRIC_VALUES", "25")  # two runs of the three
    for _ in range(3):
        run = store.create_run(models.NewRun(experiment_id=experiment_id))
        store.log_metrics(
            models.LoggedMetrics(
                metrics={"loss": 1.0, "acc": 0.5},
                step=step,
                experiment_id=experiment_id,
                run_id=run.id,
                timestamp_utc=pendulum.now("UTC"),
            )
            for step in range(10)
        )

    statements = _recorded(
        store,
        lambda: store.fetch_metrics(
            experiment_id,
            keys=frozenset({"loss", "acc"}),
            run_ids=None,
            reduction=MetricReduction.NEWEST_RUNS,
        ),
    )

    reads = [(s, p) for s, p in statements if '"UnderlyingMetricTableEntry"' in s]
    assert len(reads) == 3
    for statement, parameters in reads:
        _assert_seeks(store, postgres_settings, statement, parameters)


def test_a_sliced_read_is_as_many_statements_however_many_series_it_is_of_and_each_seeks_them(
    store: PostgresStore,
    postgres_settings: PostgresSettings,
    experiment_id: models.ExperimentId,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    A chart of 20 runs of 10 metrics waits on the database as often as one of 1 of each, whichever series are
    long and however many runs are left out.
    """
    monkeypatch.setenv("DLBOARD_MAX_METRIC_VALUES", "25")  # two runs of the four
    keys = [f"m{i}" for i in range(6)]
    for run_number in range(4):
        run = store.create_run(models.NewRun(experiment_id=experiment_id))
        store.log_metrics(
            models.LoggedMetrics(
                # Each run's short series are of other metrics than the next one's, and each long one has a
                # step sent twice.
                metrics={key: 1.0 for i, key in enumerate(keys) if step < 2 or (i + run_number) % 3},
                step=step,
                experiment_id=experiment_id,
                run_id=run.id,
                timestamp_utc=pendulum.now("UTC"),
            )
            for step in (*range(10), *([9] if run_number % 2 else []))
        )

    def read(keys: frozenset[str], run_ids: frozenset[models.RunId] | None) -> list[Statement]:
        slicing = models.MetricSlicing(slices=2, averages=frozenset({models.SliceAverage(None, 0.6)}))
        statements = _recorded(
            store,
            lambda: store.fetch_metric_slices(experiment_id, slicing, keys=keys, run_ids=run_ids),
        )
        return [s for s in statements if '"UnderlyingMetricTableEntry"' in s.sql]

    of_one = read(frozenset({"m0", "m1"}), frozenset({run.id}))
    of_many = read(frozenset(keys), None)

    # With those that have a step twice read apart from those that do not, and the values of the runs counted.
    assert len(of_many) <= len(of_one) + 2
    for statement, parameters in of_many:
        _assert_seeks(store, postgres_settings, statement, parameters)


def test_a_page_of_a_projects_cards_seeks_its_experiments_by_project(
    store: PostgresStore, postgres_settings: PostgresSettings, experiment_id: models.ExperimentId
) -> None:
    """The project page's cards: a page of its experiments, their stats, and a page of its comparisons (#502)."""
    experiment = store.get_experiment(experiment_id)
    assert experiment is not None
    me = store.get_or_create_user(models.Principal.unverified("me"))

    statements = _recorded(
        store,
        lambda: (
            store.search_experiments(experiment.project_id, name_contains="a", limit=24),
            # The REST read's next page (#834): sought from the last one's `(created_at, id)`, not counted to.
            store.search_experiments(experiment.project_id, limit=24, before=(pendulum.now("UTC"), 10)),
            store.get_experiment_stats(experiment.project_id, experiment_ids=[experiment_id]),
            store.search_comparisons(experiment.project_id, me.id, name_contains="a", limit=24),
        ),
    )

    reads = [(s, p) for s, p in statements if '"Experiment"' in s or '"Page"' in s]
    assert len(reads) >= 4
    for statement, parameters in reads:
        _assert_seeks(store, postgres_settings, statement, parameters)


def test_a_search_of_every_project_and_a_read_of_experiments_by_id_seek_their_tables(
    store: PostgresStore, postgres_settings: PostgresSettings, experiment_id: models.ExperimentId
) -> None:
    """The Ctrl+K palette's search of every project the viewer sees, and a read of just some experiments (#590)."""
    experiment = store.get_experiment(experiment_id)
    assert experiment is not None
    me = store.get_or_create_user(models.Principal.unverified("me"))
    projects = [experiment.project_id, models.ProjectId(experiment.project_id + 1)]

    statements = _recorded(
        store,
        lambda: (
            store.search_experiments_in(projects, name_contains="a", limit=25),
            store.search_comparisons_in(projects, me.id, name_contains="a", limit=25),
            store.get_experiments_by_id([experiment_id]),
        ),
    )

    reads = [(s, p) for s, p in statements if '"Experiment"' in s or '"Page"' in s]
    assert len(reads) >= 3
    for statement, parameters in reads:
        _assert_seeks(store, postgres_settings, statement, parameters)


def test_listing_a_projects_pins_seeks_the_pin_table_by_experiment(
    store: PostgresStore, postgres_settings: PostgresSettings, experiment_id: models.ExperimentId
) -> None:
    experiment = store.get_experiment(experiment_id)
    assert experiment is not None
    me = store.get_or_create_user(models.Principal.unverified("me"))
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    store.pin_runs(me.id, frozenset({run.id}))

    statements = _recorded(
        store,
        lambda: (
            store.list_pinned_runs(
                experiment.project_id,
                colors=frozenset({models.PinColor.PLAIN}),
                pinned_by=frozenset({me.id}),
                name_contains="a",
            ),
            store.pinned_run_ids(experiment.project_id, name_contains="a", limit=10),
            store.pin_counts(experiment.project_id),
            store.list_pinners(experiment.project_id),
        ),
    )

    reads = [(s, p) for s, p in statements if '"RunPin"' in s]
    assert (
        len(reads) >= 4
    )  # the count and the page, the runs, and who pinned; the experiments are fetched by `id`
    for statement, parameters in reads:
        _assert_seeks(store, postgres_settings, statement, parameters)


def test_deleting_and_purging_a_run_seek_the_per_step_tables_by_run(
    store: PostgresStore,
    postgres_settings: PostgresSettings,
    experiment_id: models.ExperimentId,
    admin: models.User,
) -> None:
    run = store.create_run(models.NewRun(experiment_id=experiment_id))

    def delete_and_purge() -> None:
        store.delete_run(run.id, admin)
        store.purge_run(run.id, admin)

    statements = _recorded(store, delete_and_purge)
    # The database deletes the run's rows itself (`ON DELETE CASCADE`), by a statement of its own that no hook sees.
    cascade: list[tuple[str, dict[str, object]]] = [
        (f'DELETE FROM "{table}" WHERE run_id = %(run_id)s', {"run_id": run.id}) for table in _BY_RUN
    ]

    reached = [
        (statement, parameters)
        for statement, parameters in [*statements, *cascade]
        if any(f'"{table}"' in statement for table in _BY_RUN) and not statement.startswith("INSERT")
    ]
    assert len(reached) > len(_BY_RUN)
    for statement, parameters in reached:
        nodes, indexes = _plan(store, postgres_settings, statement, parameters)
        assert not {n["Relation Name"] for n in nodes if n["Node Type"] == "Seq Scan"} & _BY_RUN, statement
        # With scans forbidden Postgres reads a whole index it can only filter by `run_id`, so the seek is the index's lead.
        for index in {n["Index Name"] for n in nodes if "Index Name" in n}:
            if any(f'"{table}"' in indexes[index] for table in _BY_RUN):
                assert indexes[index].endswith(("(run_id)", "(id)", _COUNTED_BY_PAGE)), (statement, index)


def test_reading_a_comparison_seeks_its_members_by_page(
    store: PostgresStore, postgres_settings: PostgresSettings, experiment_id: models.ExperimentId
) -> None:
    experiment = store.get_experiment(experiment_id)
    assert experiment is not None
    me = store.get_or_create_user(models.Principal.unverified("me"))
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    page = store.create_comparison(
        models.Page[Any, Any],
        models.NewPage[Any, Any](project_id=experiment.project_id, owner_id=me.id, name="mine"),
        frozenset({run.id}),
    )

    statements = _recorded(
        store,
        lambda: (
            store.comparison_runs(page.id),
            store.list_comparisons(experiment.project_id, me.id),
            store.add_comparison_runs(page.id, frozenset({run.id}), added_by=me.id),
            store.remove_comparison_runs(page.id, frozenset({run.id})),
        ),
    )

    reads = [(s, p) for s, p in statements if '"ComparisonRun"' in s]
    assert len(reads) >= 4
    for statement, parameters in reads:
        _assert_seeks(store, postgres_settings, statement, parameters)


def test_finding_what_has_been_in_the_trash_longest_reads_only_the_trash(
    store: PostgresStore,
    postgres_settings: PostgresSettings,
    experiment_id: models.ExperimentId,
    admin: models.User,
) -> None:
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    store.delete_run(run.id, admin)

    statements = _recorded(
        store,
        lambda: [store.trashed_before(kind, pendulum.now("UTC"), limit=10) for kind in models.EntityType],
    )

    assert len(statements) == len(models.EntityType)
    for statement, parameters in statements:
        nodes, indexes = _plan(store, postgres_settings, statement, parameters)
        assert {indexes[n["Index Name"]].split(" ON ")[0] for n in nodes if "Index Name" in n} <= {
            f'CREATE INDEX "idx_{kind}_deleted"' for kind in ("Project", "Experiment", "Run", "Artifact")
        }, statement


def test_listing_the_kinds_of_work_queued_seeks_the_queue_by_kind(
    store: PostgresStore, postgres_settings: PostgresSettings
) -> None:
    """The admin's Leftovers tab lists every kind queued: a hop per kind, not a read of a queue that may be millions long."""
    store.enqueue_work(NewWorkItem(kind=kind, key=str(i)) for kind in ("a", "b") for i in range(3))

    ((statement, parameters),) = _recorded(store, store.work_kinds)

    nodes, indexes = _plan(store, postgres_settings, statement, parameters)
    assert not [n for n in nodes if n["Node Type"] == "Seq Scan"], statement
    used = [indexes[n["Index Name"]] for n in nodes if "Index Name" in n]
    assert used, statement
    assert all('"WorkItem" USING btree (kind,' in index for index in used), used
