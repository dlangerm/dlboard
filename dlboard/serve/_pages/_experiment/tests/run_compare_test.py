"""Tests for the run-compare modal's URL state, row building, paging and loading."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pendulum
import pytest
from pydantic import ValidationError

from dlboard import models
from dlboard.serve._pages._experiment._page_model import BasicExperimentPage
from dlboard.serve._pages._experiment._run_compare import (
    COMPARE_PAGE_SIZE,
    MAX_COMPARED_RUNS,
    CompareIndex,
    CompareKey,
    CompareMode,
    ComparePage,
    CompareQuery,
    Described,
    RowKind,
    compared_scope,
    comparison_page,
    comparison_rows,
    filtered_index,
    load_compared,
    load_run_compare,
    run_field,
)

if TYPE_CHECKING:
    from dlboard.models import FlatHparamDict
    from dlboard.plugins.data_stores.sqlite import SQLLiteStore

_HPARAMS: dict[models.RunId, FlatHparamDict] = {
    models.RunId(1): {"lr": 0.1, "opt": "adam", "seed": 0},
    models.RunId(2): {"lr": 0.1, "opt": "sgd"},
}
_CONTEXT: dict[models.RunId, FlatHparamDict] = {
    models.RunId(1): {"git/commit": "abc1", "host": "gpu-1"},
    models.RunId(2): {"git/commit": "def2", "host": "gpu-1"},
}
_DESCRIBED = Described(hparams=_HPARAMS, context=_CONTEXT)
_RUNS = [models.RunId(1), models.RunId(2)]
_METRICS = {models.RunId(1): {"loss": 0.5}, models.RunId(2): {"loss": 0.4}}


@pytest.mark.parametrize(
    ("query", "runs", "mode", "search"),
    [
        ({}, [], CompareMode.DIFF, ""),
        ({"compare": "3,7,9"}, [3, 7, 9], CompareMode.DIFF, ""),
        ({"compare": "3", "compare_mode": "all", "compare_q": "lr"}, [3], CompareMode.ALL, "lr"),
        ({"compare": "", "view": "4"}, [], CompareMode.DIFF, ""),
        # Malformed links open nothing rather than breaking the page.
        ({"compare": "3,x"}, [], CompareMode.DIFF, ""),
        ({"compare": ",".join(map(str, range(MAX_COMPARED_RUNS + 1)))}, [], CompareMode.DIFF, ""),
        # A bad value costs only itself: the runs it names are still compared, in the default mode (#672).
        ({"compare": "3", "compare_mode": "sideways"}, [3], CompareMode.DIFF, ""),
    ],
)
def test_compare_query_parses_the_url(
    query: dict[str, str], runs: list[models.RunId], mode: CompareMode, search: str
) -> None:
    parsed = CompareQuery.from_query(query)

    assert (parsed.runs, parsed.mode, parsed.search) == (runs, mode, search)


@pytest.mark.parametrize(
    ("query", "page"),
    [({}, 1), ({"compare": "3", "compare_page": "4"}, 4), ({"compare": "3", "compare_page": "x"}, 1)],
)
def test_compare_query_reads_the_page(query: dict[str, str], page: int) -> None:
    assert CompareQuery.from_query(query).page == page


def _rows() -> list[dict[str, Any]]:
    return comparison_rows(_RUNS, _DESCRIBED, metrics=_METRICS)


def test_comparison_rows_list_hparams_then_context_then_metrics_and_flag_changes_from_the_baseline() -> None:
    rows = {row["key"]: row for row in _rows()}

    assert [row["key"] for row in _rows()] == ["lr", "opt", "seed", "git/commit", "host", "loss"]
    assert rows["lr"]["_changed"] == []
    assert rows["opt"]["_changed"] == [run_field(models.RunId(2))]
    # A key only some runs logged counts as a difference.
    assert rows["seed"][run_field(models.RunId(2))] is None
    assert rows["seed"]["_differs"]
    assert (rows["git/commit"]["kind"], rows["git/commit"]["_changed"]) == (
        "Context",
        [run_field(models.RunId(2))],
    )
    assert rows["loss"]["kind"] == "Metric (latest)"


def test_a_hyperparameter_and_a_context_fact_of_one_name_are_each_their_own_row() -> None:
    described = Described(
        hparams={models.RunId(1): {"host": "mine"}}, context={models.RunId(1): {"host": "gpu-1"}}
    )

    rows = comparison_rows(
        [models.RunId(1)], described.only([CompareKey("host", RowKind.CONTEXT, differs=False)]), {}
    )

    assert [(row["kind"], row[run_field(models.RunId(1))]) for row in rows] == [("Context", "gpu-1")]


def _index() -> CompareIndex:
    return CompareIndex.of(_RUNS, _DESCRIBED, _METRICS)


def test_the_index_keeps_each_keys_order_kind_and_whether_it_differs() -> None:
    assert _index().entries == [
        CompareKey("lr", RowKind.HPARAM, differs=False),
        CompareKey("opt", RowKind.HPARAM, differs=True),
        CompareKey("seed", RowKind.HPARAM, differs=True),
        CompareKey("git/commit", RowKind.CONTEXT, differs=True),
        CompareKey("host", RowKind.CONTEXT, differs=False),
        CompareKey("loss", RowKind.METRIC, differs=True),
    ]


def test_the_index_is_what_a_page_request_sends_back_in_columns() -> None:
    sent = _index().model_dump()

    assert sent == {
        "keys": ["lr", "opt", "seed", "git/commit", "host", "loss"],
        "hparams": 3,
        "context": 2,
        "differs": "011101",
    }
    assert CompareIndex.model_validate(sent) == _index()


@pytest.mark.parametrize(
    "sent",
    [
        {"keys": ["a"], "hparams": 0, "differs": ""},
        {"keys": ["a"], "hparams": 2, "differs": "1"},
        {"keys": ["a"], "hparams": 1, "context": 1, "differs": "1"},
        {"keys": ["a"], "hparams": 0, "differs": "x"},
    ],
    ids=[
        "a-flag-missing",
        "more-hyperparameters-than-keys",
        "more-described-than-keys",
        "a-flag-that-is-neither",
    ],
)
def test_an_index_the_browser_sends_back_wrong_is_refused(sent: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CompareIndex.model_validate(sent)


@pytest.mark.parametrize(
    ("mode", "search", "expected"),
    [
        (CompareMode.ALL, "", ["lr", "opt", "seed", "git/commit", "host", "loss"]),
        (CompareMode.DIFF, "", ["opt", "seed", "git/commit", "loss"]),
        (CompareMode.ALL, "LR", ["lr"]),
        (CompareMode.ALL, "adam", ["opt"]),
        (CompareMode.ALL, "0", ["lr", "seed"]),
        # A context fact's values are searched as a hyperparameter's are.
        (CompareMode.ALL, "def2", ["git/commit"]),
        # A metric's values are not searched, only its name.
        (CompareMode.ALL, "0.4", []),
        (CompareMode.DIFF, "lr", []),
        (CompareMode.ALL, "none-such", []),
    ],
)
def test_filtered_index_filters_by_mode_and_search(
    mode: CompareMode, search: str, expected: list[str]
) -> None:
    assert [entry.key for entry in filtered_index(_index(), mode, search, _DESCRIBED)] == expected


def test_load_run_compare_reads_the_picked_runs_latest_values_and_ignores_foreign_ones(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    project = store.create_project(models.NewProject(name="other", description="d"))
    other_experiment = store.create_experiment(models.NewExperiment(project_id=project.id))
    runs = [store.create_run(models.NewRun(experiment_id=experiment_id)) for _ in range(3)]
    foreign = store.create_run(models.NewRun(experiment_id=other_experiment.id))
    for run, lr in zip(runs, (0.1, 0.1, 0.3), strict=True):
        store.log_hyperparams(models.NewHyperParams.from_raw(run.id, experiment_id, {"lr": lr}))
    for step, loss in ((0, 2.0), (1, 1.0)):
        store.log_metrics(
            [
                models.LoggedMetrics(
                    metrics={"loss": loss},
                    step=step,
                    experiment_id=experiment_id,
                    run_id=runs[0].id,
                    timestamp_utc=pendulum.datetime(2026, 1, 1, tz="UTC"),
                )
            ]
        )

    picked = [runs[2].id, foreign.id, runs[0].id]
    comparison = load_run_compare(store, {experiment_id: frozenset(picked)}, picked)

    # Only this experiment's runs, in the order picked (the first is the baseline), and not the unpicked run.
    assert [run.id for run in comparison.runs] == [runs[2].id, runs[0].id]
    assert comparison.index.entries == [
        CompareKey("lr", RowKind.HPARAM, differs=True),
        CompareKey("loss", RowKind.METRIC, differs=True),
    ]


def test_load_run_compare_copes_with_runs_that_logged_nothing(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    run = store.create_run(models.NewRun(experiment_id=experiment_id))

    assert load_run_compare(store, {experiment_id: frozenset()}, []).runs == []
    comparison = load_run_compare(store, {experiment_id: frozenset({run.id})}, [run.id])
    assert ([r.id for r in comparison.runs], comparison.index.entries) == ([run.id], [])


def test_a_page_lists_its_keys_and_reads_only_their_values(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    first, second = (store.create_run(models.NewRun(experiment_id=experiment_id)) for _ in range(2))
    names = [f"metric_{i:03d}" for i in range(COMPARE_PAGE_SIZE + 1)]
    for run, offset in ((first, 0.0), (second, 1.0)):
        store.log_metrics(
            [
                models.LoggedMetrics(
                    metrics={name: i + offset for i, name in enumerate(names)},
                    step=0,
                    experiment_id=experiment_id,
                    run_id=run.id,
                    timestamp_utc=pendulum.datetime(2026, 1, 1, tz="UTC"),
                )
            ]
        )
    comparison = load_run_compare(
        store, {experiment_id: frozenset({first.id, second.id})}, [first.id, second.id]
    )

    def page(number: int) -> ComparePage:
        return comparison_page(
            store,
            comparison.runs,
            comparison.described,
            comparison.index,
            CompareMode.DIFF,
            "",
            number,
        )

    last = page(2)

    assert [row["key"] for row in last.rows] == names[COMPARE_PAGE_SIZE:]
    assert last.rows[0][run_field(second.id)] == pytest.approx(COMPARE_PAGE_SIZE + 1.0)
    assert (last.matching, last.number, last.total) == (COMPARE_PAGE_SIZE + 1, 2, 2)
    # A page past the last one shows the last.
    assert page(9).number == 2


def test_a_page_of_no_runs_is_empty(store: SQLLiteStore, experiment_id: models.ExperimentId) -> None:
    runs, described = load_compared(store, {experiment_id: frozenset()}, [])
    page = comparison_page(store, runs, described, CompareIndex(), CompareMode.ALL, "", 3)

    assert (page.rows, page.matching, page.number, page.total) == ([], 0, 1, 1)


def test_a_comparison_diffs_its_own_runs_of_each_experiment_and_no_other(store: SQLLiteStore) -> None:
    """A link naming a run that is not in the comparison reaches nothing of it, of any experiment (#497)."""
    project_id = store.create_project(models.NewProject(name="p", description="")).id
    first, second = (
        store.create_experiment(models.NewExperiment(project_id=project_id)).id for _ in range(2)
    )
    members = [store.create_run(models.NewRun(experiment_id=e)) for e in (first, second)]
    outsider = store.create_run(models.NewRun(experiment_id=first))
    for run, lr in zip(members, (0.1, 0.3), strict=True):
        store.log_hyperparams(models.NewHyperParams.from_raw(run.id, run.experiment_id, {"lr": lr}))
    comparison = store.create_comparison(
        BasicExperimentPage,
        models.NewPage[Any, Any](
            project_id=project_id,
            owner_id=store.get_or_create_user(models.Principal.unverified("a")).id,
            name="c",
        ),
        frozenset(run.id for run in members),
    )
    picked = [members[1].id, outsider.id, members[0].id]

    scope = compared_scope(store, cast("BasicExperimentPage", comparison), picked)
    compared = load_run_compare(store, scope, picked)

    assert scope == {first: frozenset({members[0].id}), second: frozenset({members[1].id})}
    assert [run.id for run in compared.runs] == [members[1].id, members[0].id]  # in the order picked
    assert compared.index.entries == [CompareKey("lr", RowKind.HPARAM, differs=True)]


def test_a_comparison_lists_what_produced_each_run_as_its_context(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    runs = [store.create_run(models.NewRun(experiment_id=experiment_id)) for _ in range(2)]
    for run, commit in zip(runs, ("abc1", "def2"), strict=True):
        store.record_run_context(
            models.NewRunContext(
                run_id=run.id, experiment_id=experiment_id, git_commit=commit, hostname="gpu-1"
            )
        )
    picked = [run.id for run in runs]

    comparison = load_run_compare(store, {experiment_id: frozenset(picked)}, picked)

    assert comparison.index.entries == [
        CompareKey("git/commit", RowKind.CONTEXT, differs=True),
        CompareKey("host", RowKind.CONTEXT, differs=False),
    ]
