"""The diff chart: a run's uncommitted changes parsed into files, and read and drawn a page of files at a time."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

import pandas as pd
import pytest
from dash._utils import to_json
from hypothesis import given
from hypothesis import strategies as st

from dlboard import models
from dlboard.models import EXPERIMENT_COLUMN, RUN_CONTEXT_DIFF_KEY, RUN_NAME_COLUMN, artifact_column
from dlboard.plugins.charts.git_diff import (
    GitDiffChart,
    GitDiffSettings,
    LineKind,
    Shown,
    draw_page,
    line_kind,
    parse_diff,
)
from dlboard.plugins.data_stores._blob_store import blob_key
from dlboard.plugins.data_stores.filesystem import FSBlobs

if TYPE_CHECKING:
    from pathlib import Path

    from dlboard.conftest import MakeBlobStore
    from dlboard.plugins.data_stores.sqlite import SQLLiteStore

_TEXT = st.text(alphabet="ab -+@\\", max_size=6)
_LINE = st.tuples(st.sampled_from(["+", "-", " "]), _TEXT).map("".join)
_FILE = st.tuples(st.sampled_from(["a.py", "src/b c.py", "d"]), st.lists(_LINE, min_size=1, max_size=6))


def _diff(files: list[tuple[str, list[str]]]) -> str:
    """`files` as `git diff` writes them: a header each, then one hunk of their lines."""
    return "".join(
        f"diff --git a/{path} b/{path}\nindex 1..2 100644\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n"
        + "".join(f"{line}\n" for line in lines)
        for path, lines in files
    )


@given(st.lists(_FILE, max_size=4))
def test_a_diff_parses_back_to_its_files_their_lines_and_what_they_add_and_remove(
    files: list[tuple[str, list[str]]],
) -> None:
    parsed = parse_diff(_diff(files))

    assert [(f.path, list(f.lines[1:])) for f in parsed] == files
    assert [(f.added, f.removed) for f in parsed] == [
        (sum(line.startswith("+") for line in lines), sum(line.startswith("-") for line in lines))
        for _, lines in files
    ]
    assert all(line_kind(f.lines[0]) is LineKind.HUNK for f in parsed)


@pytest.mark.parametrize(
    ("header", "path", "notes"),
    [
        pytest.param(
            ["diff --git a/gone.py b/gone.py", "deleted file mode 100644", "--- a/gone.py", "+++ /dev/null"],
            "gone.py",
            ["deleted file mode 100644"],
            id="a-file-deleted-is-named-by-where-it-was",
        ),
        pytest.param(
            ["diff --git a/w.bin b/w.bin", "Binary files a/w.bin and b/w.bin differ"],
            "w.bin",
            ["Binary files a/w.bin and b/w.bin differ"],
            id="a-binary-file-has-no-hunks-and-says-so",
        ),
        pytest.param(
            [
                "diff --git a/old.py b/new.py",
                "similarity index 100%",
                "rename from old.py",
                "rename to new.py",
            ],
            "new.py",
            ["similarity index 100%", "rename from old.py", "rename to new.py"],
            id="a-file-renamed-is-named-by-where-it-is",
        ),
    ],
)
def test_a_files_header_names_it_and_says_what_its_hunks_cannot(
    header: list[str], path: str, notes: list[str]
) -> None:
    (parsed,) = parse_diff("\n".join(header) + "\n")

    assert (parsed.path, list(parsed.notes), parsed.lines) == (path, notes, ())


def _frame() -> pd.DataFrame:
    """Two runs that logged a diff, and one that did not, as the panel reads them: a URL a run."""
    return pd.DataFrame(
        {
            "run_id": [3, 7, 5],
            "step": [0, 0, 0],
            EXPERIMENT_COLUMN: [1, 1, 1],
            RUN_NAME_COLUMN: ["early", "late", "clean"],
            artifact_column(RUN_CONTEXT_DIFF_KEY): ["/a/3", "/a/7", float("nan")],
        }
    )


def test_the_run_picker_lists_the_runs_that_logged_a_diff_newest_first_and_shows_the_newest() -> None:
    rendered: dict[str, Any] = json.loads(
        cast("str", to_json(GitDiffChart.render(GitDiffSettings(), _frame())))
    )
    bar, _, store = rendered["props"]["children"]
    select: dict[str, Any] = bar["props"]["children"][0]["props"]
    shown: dict[str, Any] = store["props"]["data"]

    assert ([option["label"] for option in select["data"]], select["value"]) == (["late", "early"], "7")
    assert Shown.model_validate(shown).run_id == 7


def test_runs_that_logged_no_diff_say_how_to_log_one() -> None:
    rendered = cast("str", to_json(GitDiffChart.render(GitDiffSettings(), pd.DataFrame())))

    assert "DLBOARD_CONTEXT_DIFF=true" in rendered


@pytest.mark.parametrize(
    ("page", "position", "files"),
    [
        pytest.param(1, "Files 1-2 of 5", ["f0.py", "f1.py"], id="the-first"),
        pytest.param(3, "Files 5-5 of 5", ["f4.py"], id="the-last"),
        pytest.param(9, "Files 5-5 of 5", ["f4.py"], id="past-the-last-is-the-last"),
    ],
)
def test_a_page_of_files_is_read_from_the_runs_diff_and_a_long_file_is_cut(  # noqa: PLR0913 -- the fixtures it reads through
    store: SQLLiteStore,
    experiment_id: models.ExperimentId,
    tmp_path: Path,
    make_blob_store: MakeBlobStore,
    page: int,
    position: str,
    files: list[str],
) -> None:
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    blobs = FSBlobs(tmp_path / "artifacts")
    ref = blobs.ref_for(blob_key(experiment_id, run.id, RUN_CONTEXT_DIFF_KEY, 0, "git.diff"))
    staged = tmp_path / "git.diff"
    staged.write_text(_diff([(f"f{i}.py", ["+x"] * (20 if i == 4 else 1)) for i in range(5)]))
    blobs.write(staged, ref)
    store.log_artifact_refs(
        [
            models.Artifact(
                key=RUN_CONTEXT_DIFF_KEY,
                fname="git.diff",
                run_id=run.id,
                experiment_id=experiment_id,
                step=0,
                ref=str(ref),
            )
        ]
    )
    shown = Shown(
        experiment_id=experiment_id,
        run_id=run.id,
        key=RUN_CONTEXT_DIFF_KEY,
        page=page,
        files_per_page=2,
        max_lines=10,
    )

    drawn, said, pages = draw_page(shown, store, make_blob_store(blobs, 1))

    rendered = cast("str", to_json(drawn))
    assert (said, pages) == (position, 3)
    assert [f for f in (f"f{i}.py" for i in range(5)) if f in rendered] == files
    assert ("11 more lines not shown" in rendered) is (page >= 3)  # the hunk's header and 20 lines, cut at 10


def test_a_run_whose_diff_cannot_be_read_says_so(
    store: SQLLiteStore, experiment_id: models.ExperimentId, make_blob_store: MakeBlobStore, tmp_path: Path
) -> None:
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    shown = Shown(
        experiment_id=experiment_id, run_id=run.id, key=RUN_CONTEXT_DIFF_KEY, files_per_page=2, max_lines=10
    )

    drawn, said, pages = draw_page(shown, store, make_blob_store(FSBlobs(tmp_path), 1))

    assert ("could not be read" in cast("str", to_json(drawn)), said, pages) == (True, "", 1)
