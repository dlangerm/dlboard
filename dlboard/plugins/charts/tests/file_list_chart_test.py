"""Tests for the file-list chart: files by run and step with download links, grouped by kind and paged."""

from __future__ import annotations

import itertools
import json
from typing import TYPE_CHECKING, Any, cast

import pandas as pd
import pendulum
import pytest
from dash._utils import to_json
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from dlboard import models
from dlboard.plugins.charts import file_list
from dlboard.plugins.charts.file_list import FileListChart, FileListSettings

if TYPE_CHECKING:
    from collections.abc import Sequence

    from dlboard.plugins.data_stores.sqlite import SQLLiteStore

pytestmark = pytest.mark.usefixtures("_plain_artifact_urls")


_LOGGED: list[tuple[int, int, int, str, dict[str, models.TagValue]]] = [
    (1, 1, 0, "ckpt/b.ckpt", {"tag": "best_k"}),
    (2, 1, 1, "ckpt/a.ckpt", {"tag": "latest"}),
    (3, 2, 0, "ckpt/a.ckpt", {"tag": "best", "score": "0.9"}),
    (4, 1, 2, "ckpt/b.ckpt", {"tag": "best_k"}),
    (9, 2, 0, "other", {}),
]
_CHECKPOINTS = [
    models.ListedArtifact(id, run_id, step, key, f"r://{id}", pendulum.datetime(2026, 1, 1), tags)
    for id, run_id, step, key, tags in _LOGGED
]
"""Two runs' checkpoints under `ckpt/`, one key per file as `DLBoardLogger` logs them, and a file beside them."""


def _nodes(node: Any) -> list[dict[str, Any]]:  # noqa: ANN401
    """Every component in a serialized Dash tree, depth first."""
    match node:
        case {"props": props}:
            return [
                cast("dict[str, Any]", node),
                *_nodes(props.get("children")),  # pyrefly: ignore [unknown-argument-type]
            ]
        case list():
            return [found for child in cast("list[Any]", node) for found in _nodes(child)]
        case _:
            return []


def _render(
    settings: FileListSettings, files: Sequence[models.ListedArtifact] = _CHECKPOINTS
) -> list[dict[str, Any]]:
    return _nodes(json.loads(cast("str", to_json(FileListChart.render(settings, _df(settings, files))))))


def _grids(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [n["props"] for n in nodes if n["type"] == "AgGrid"]


def _df(settings: FileListSettings, files: Sequence[models.ListedArtifact] = _CHECKPOINTS) -> pd.DataFrame:
    """What a panel reads of `files` for the list: those under its key or prefix, a row for each."""
    return pd.DataFrame(
        {
            "run_id": file.run_id,
            "step": file.step,
            settings.column: (file,),
            models.RUN_NAME_COLUMN: ["alpha", "beta"][file.run_id - 1],
            models.EXPERIMENT_COLUMN: 7,
        }
        for file in files
        if (file.key == settings.key if settings.key else file.key.startswith(settings.key_prefix))
    )


def test_a_prefix_lists_every_file_under_it_by_run_then_step() -> None:
    nodes = _render(FileListSettings(key_prefix="ckpt/"))

    rows = [row for grid in _grids(nodes) for row in grid["rowData"]]

    assert sorted((row["run"], row["step"], row["file"].partition("?")[0]) for row in rows) == [
        ("alpha", 0, "[b.ckpt](/artifact/1"),
        ("alpha", 1, "[a.ckpt](/artifact/2"),
        ("alpha", 2, "[b.ckpt](/artifact/4"),
        ("beta", 0, "[a.ckpt](/artifact/3"),
    ]


def test_one_key_lists_only_that_key() -> None:
    nodes = _render(FileListSettings(key="other"))

    [grid] = _grids(nodes)

    assert [(row["run"], row["file"].partition("?")[0]) for row in grid["rowData"]] == [
        ("beta", "[other](/artifact/9")
    ]


def test_files_are_split_into_a_tab_per_kind_with_the_ones_you_look_for_first() -> None:
    nodes = _render(FileListSettings(key_prefix="ckpt/"))

    assert [n["props"]["value"] for n in nodes if n["type"] == "TabsTab"] == ["Latest", "Best", "Top-k"]
    assert [n["props"]["children"] for n in nodes if n["type"] == "Badge"] == ["1", "1", "2"]
    assert [grid["rowData"][0]["group"] for grid in _grids(nodes)] == ["Latest", "Best", "Top-k"]


def test_a_score_column_only_appears_where_something_has_a_score() -> None:
    nodes = _render(FileListSettings(key_prefix="ckpt/"))

    fields = {
        grid["rowData"][0]["group"]: [column["field"] for column in grid["columnDefs"]]
        for grid in _grids(nodes)
    }

    assert fields == {
        "Latest": ["run", "file", "step"],
        "Best": ["run", "file", "step", "score"],
        "Top-k": ["run", "file", "step"],
    }


def test_files_of_one_kind_get_no_tabs() -> None:
    of_a_kind = [file._replace(tags={models.FILE_KIND_TAG: "checkpoint"}) for file in _CHECKPOINTS]

    nodes = _render(FileListSettings(key="other"), of_a_kind)

    assert not [n for n in nodes if n["type"] == "TabsTab"]
    assert len(_grids(nodes)) == 1


def test_the_page_size_is_a_setting() -> None:
    [grid] = _grids(_render(FileListSettings(key="other", page_size=25)))

    assert grid["dashGridOptions"]["pagination"] is True
    assert grid["dashGridOptions"]["paginationPageSize"] == 25


@pytest.mark.parametrize(
    "settings",
    [
        pytest.param(FileListSettings(key="nope"), id="no-such-key"),
        pytest.param(FileListSettings(key_prefix="nope/"), id="no-such-prefix"),
    ],
)
def test_render_says_so_when_there_is_nothing_logged(settings: FileListSettings) -> None:
    texts = [n["props"]["children"] for n in _render(settings) if n["type"] == "Text"]

    assert texts == [f"No artifacts logged for '{settings.label}'"]


@pytest.mark.parametrize("fields", [{}, {"key": "a", "key_prefix": "b/"}])
def test_a_list_is_of_exactly_one_key_or_prefix(fields: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        FileListSettings.model_validate(fields)


def test_what_the_list_needs_fetched_follows_whether_it_names_a_key_or_a_prefix() -> None:
    by_key, by_prefix = FileListSettings(key="a"), FileListSettings(key_prefix="b/")

    assert FileListChart.data_request(by_key) == models.DataRequest(
        artifacts=frozenset({"a"}), artifact_reading=models.ArtifactReading.LISTED
    )
    assert FileListChart.data_request(by_prefix) == models.DataRequest(
        artifact_prefixes=frozenset({"b/"}), artifact_reading=models.ArtifactReading.LISTED
    )


_MANY = [
    file._replace(id=at, step=at % 7, tags={"score": at % 5} if at % 3 else {})
    for at, file in enumerate(itertools.islice(itertools.cycle(_CHECKPOINTS[:4]), file_list._ROWS_SENT + 1))
]
"""More files than a list sends whole."""


def test_a_list_too_long_to_send_says_what_its_rows_are_of_and_sends_none() -> None:
    settings = FileListSettings(key_prefix="ckpt/")

    [grid] = _grids(_render(settings, _MANY))

    assert grid["rowModelType"] == "infinite"
    assert "rowData" not in grid
    stored = next(n["props"] for n in _render(settings, _MANY) if n["type"] == "Store")
    assert file_list._Listed.model_validate(cast("object", stored["data"])) == file_list._Listed(
        settings=settings, group="Files", runs={7: {1: "alpha", 2: "beta"}}
    )


def _asked(files: list[file_list._File], **asked: object) -> dict[str, Any]:
    whole = {"startRow": 0, "endRow": len(files)}
    return file_list._RowsAsked.model_validate(whole | asked).of(files)


@given(
    columns=st.lists(st.sampled_from(["run", "file", "step", "score"]), max_size=3, unique=True),
    way=st.sampled_from(["asc", "desc"]),
    block=st.integers(50, 600),
)
def test_a_long_lists_blocks_are_its_files_in_the_order_asked(
    columns: list[str], way: str, block: int
) -> None:
    """The first column asked for counts most, and a file with no score comes before any other."""
    files = file_list._files(_MANY, {1: "alpha", 2: "beta"})
    sort = [{"colId": column, "sort": way} for column in columns]

    rows = [
        row
        for start in range(0, len(files), block)
        for row in _asked(files, startRow=start, endRow=start + block, sortModel=sort)["rowData"]
    ]

    def key(file: file_list._File) -> list[tuple[bool, Any]]:
        values = [file.value(file_list._Column(column)) for column in columns]
        return [(value is not None, value or 0) for value in values]

    assert rows == [file.row() for file in sorted(files, key=key, reverse=way == "desc")]


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        pytest.param({"file": {"type": "contains", "filter": "A.CK"}}, {2, 3}, id="text-in-any-case"),
        pytest.param({"run": {"type": "equals", "filter": "alpha"}}, {1, 2, 4}, id="a-run"),
        pytest.param({"step": {"type": "greaterThan", "filter": 0}}, {2, 4}, id="a-later-step"),
        pytest.param({"step": {"type": "lessThan", "filter": 1}}, {1, 3, 9}, id="an-earlier-step"),
        pytest.param({"score": {"type": "equals", "filter": 0.9}}, {3}, id="a-score-only-some-have"),
        pytest.param(
            {"run": {"type": "contains", "filter": "a"}, "step": {"type": "equals", "filter": 0}},
            {1, 3, 9},
            id="two-columns",
        ),
    ],
)
def test_a_long_list_is_filtered_as_the_browser_would(
    filters: dict[str, dict[str, object]], expected: set[int]
) -> None:
    files = file_list._files(_CHECKPOINTS, {1: "alpha", 2: "beta"})

    answer = _asked(files, filterModel=filters)

    assert answer["rowCount"] == len(expected)
    assert answer["rowData"] == [file.row() for file in files if file.listed.id in expected]


def test_a_long_lists_rows_are_read_from_the_runs_it_draws_and_its_group(
    store: SQLLiteStore, experiment_id: int
) -> None:
    drawn, hidden = (store.create_run(models.NewRun(experiment_id=experiment_id)).id for _ in range(2))
    store.log_artifact_refs(
        models.Artifact(
            key=f"ckpt/{tag}",
            fname="a",
            ref="r://a",
            step=0,
            tags={"tag": tag},
            run_id=run,
            experiment_id=experiment_id,
        )
        for run in (drawn, hidden)
        for tag in ("best", "latest")
    )
    listed = file_list._Listed(
        settings=FileListSettings(key_prefix="ckpt/"), group="Best", runs={experiment_id: {drawn: "alpha"}}
    )

    answer = file_list.rows_asked(
        store, listed, file_list._RowsAsked.model_validate({"startRow": 0, "endRow": 100})
    )

    assert answer["rowCount"] == 1
    assert [(row["run"], row["file"].partition("]")[0]) for row in answer["rowData"]] == [("alpha", "[best")]
