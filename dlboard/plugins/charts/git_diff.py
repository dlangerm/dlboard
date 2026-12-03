"""
A run's uncommitted changes (`RUN_CONTEXT_DIFF_KEY`, logged with `DLBOARD_CONTEXT_DIFF=true`) as a diff, a page of files at a time.

The panel reads only which runs logged one. The server reads the diff of the run picked (at most `DLBOARD_GIT_DIFF_READ_KB`
of it), parses it and sends the page of files on show, so the browser never holds more than a page however big the diff is.
Each file shows its hunks, added and removed lines coloured, under its name and how many lines it adds and removes; a
file longer than the chart's `max_lines` is cut, and says how much was left out.

Only someone who can read the run sees it: the artifact is found through the request's authorized store, as any chart's.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
import typing
from enum import StrEnum
from pathlib import Path
from typing import Any, Final, cast

import dash
import dash_mantine_components as dmc
import pandas as pd
from dash import html
from dash.exceptions import PreventUpdate
from pydantic import AnyUrl, BaseModel, Field, PositiveInt
from pydantic_settings import BaseSettings, SettingsConfigDict

from dlboard.models import (
    DISPLAY_SECTION,
    EXPERIMENT_COLUMN,
    FILE_KIND_TAG,
    RUN_CONTEXT_DIFF_KEY,
    RUN_NAME_COLUMN,
    ChartType,
    ColumnKind,
    DataRequest,
    FileKind,
    MetricColumn,
    RenderContext,
    artifact_column,
)
from dlboard.serve import AssetKind, get_artifact_store, get_data_store, serve_asset
from dlboard.serve._pages._dash_helpers import TriggeredId, require_triggered_id

if typing.TYPE_CHECKING:
    from dash.development.base_component import Component

    from dlboard.models import Artifact, ArtifactStore, DataStore

_CSS_PATH: Final = Path(__file__).with_name("git_diff.css")
_RUN: Final = "dl-diff-run"
_SHOWN: Final = "dl-diff-shown"
_PAGE: Final = "dl-diff-page"
_BODY: Final = "dl-diff-body"
_POSITION: Final = "dl-diff-position"
_KB: Final = 1024

_NOTES: Final = (
    "new file mode",
    "deleted file mode",
    "old mode",
    "new mode",
    "rename from",
    "rename to",
    "similarity index",
    "Binary files",
)
"""The lines before a file's hunks that say something its hunks don't: it is new, gone, renamed, binary, made executable."""


class GitDiffServerSettings(BaseSettings):
    """`DLBOARD_*` environment variables bounding what the server reads of a diff."""

    model_config = SettingsConfigDict(env_prefix="DLBOARD_")

    git_diff_read_kb: PositiveInt = 4096
    """The most of one diff the chart reads: past it, the diff is cut, and the chart says so."""


class LineKind(StrEnum):
    """What a line of a file's hunks is, which is how it is coloured."""

    CONTEXT = "context"
    ADDED = "added"
    REMOVED = "removed"
    HUNK = "hunk"
    """A hunk's header (`@@ -1,4 +1,5 @@`): where in the file it is."""
    NOTE = "note"
    """`\\ No newline at end of file`."""


def line_kind(line: str) -> LineKind:
    """What `line`, of a file's hunks, is: by its first character, as a unified diff marks it."""
    match line[:1]:
        case "+":
            return LineKind.ADDED
        case "-":
            return LineKind.REMOVED
        case "@":
            return LineKind.HUNK
        case "\\":
            return LineKind.NOTE
        case _:
            return LineKind.CONTEXT


class DiffFile(typing.NamedTuple):
    """One file's changes: its path, what its header says of it, its hunks' lines, and how many it adds and removes."""

    path: str
    notes: tuple[str, ...]
    lines: tuple[str, ...]
    added: int
    removed: int


def _path(header: list[str]) -> str:
    """A file's path: where it is now, or where it was if it is gone (`+++ /dev/null`), from its header."""
    for prefix in ("+++ b/", "rename to ", "--- a/"):
        if found := next((line.removeprefix(prefix) for line in header if line.startswith(prefix)), None):
            return found
    # A binary or a mode-only change has no `---`/`+++`: the `diff --git a/... b/...` line names it.
    return header[0].removeprefix("diff --git ").partition(" b/")[2] or header[0]


def parse_diff(text: str) -> list[DiffFile]:
    """The files `git diff` output changes, in its order. Anything before the first `diff --git` is not a file's, and dropped."""
    files: list[DiffFile] = []
    for chunk in re.split(r"^(?=diff --git )", text, flags=re.MULTILINE):
        if not chunk.startswith("diff --git "):
            continue
        lines = chunk.splitlines()
        start = next((at for at, line in enumerate(lines) if line.startswith("@@")), len(lines))
        header, hunks = lines[:start], tuple(lines[start:])
        kinds = [line_kind(line) for line in hunks]
        files.append(
            DiffFile(
                path=_path(header),
                notes=tuple(line for line in header if line.startswith(_NOTES)),
                lines=hunks,
                added=kinds.count(LineKind.ADDED),
                removed=kinds.count(LineKind.REMOVED),
            )
        )
    return files


class GitDiffSettings(BaseModel, frozen=True, extra="forbid", use_attribute_docstrings=True):
    """Diff settings."""

    key: str = RUN_CONTEXT_DIFF_KEY
    """The artifact key the diff is logged under."""
    files_per_page: int = Field(default=10, ge=1, le=100)
    """How many files each page shows."""
    max_lines: int = Field(default=400, ge=10, le=5000)
    """The most lines of one file shown: a longer file is cut, and says how many lines were left out."""
    width: typing.Annotated[int, DISPLAY_SECTION] = Field(default=760, ge=320)
    """Width in px where the panel packs its charts; in a grid, the chart fills its cell."""


class Shown(BaseModel, frozen=True, extra="forbid"):
    """The page on show, of which run's diff, and how a page is cut: all the server needs to draw it."""

    experiment_id: int
    run_id: int
    key: str
    page: int = Field(default=1, ge=1)
    files_per_page: int
    max_lines: int


class _PageWay(StrEnum):
    PREVIOUS = "previous"
    NEXT = "next"


class _PageId(TriggeredId, frozen=True, extra="forbid"):
    instance: str
    way: _PageWay


def _instance_id(parameters: GitDiffSettings, chart_id: str) -> str:
    """One per chart and settings: the editor's preview of a chart must not share its ids."""
    raw = json.dumps([chart_id, parameters.model_dump()], sort_keys=True)
    return hashlib.shake_256(raw.encode()).hexdigest(8)


def _runs(dataframe: pd.DataFrame, key: str) -> dict[int, tuple[int, str]]:
    """The runs that logged a diff under `key`, newest first, each with its experiment and its name."""
    url_column = artifact_column(key)
    if dataframe.empty or url_column not in dataframe.columns:
        return {}
    logged = dataframe[dataframe[url_column].notna()].drop_duplicates(MetricColumn.RUN_ID)
    found: dict[int, tuple[int, str]] = {}
    for row in logged.to_dict("records"):
        run = int(row[MetricColumn.RUN_ID])
        name = row.get(RUN_NAME_COLUMN)
        found[run] = (int(row[EXPERIMENT_COLUMN]), name if isinstance(name, str) else f"Run {run}")
    return {run: found[run] for run in sorted(found, reverse=True)}


def _file_view(file: DiffFile, max_lines: int) -> Component:
    """A file, open to its hunks: each run of lines of one kind a block, so a page is a few dozen nodes, not a node a line."""
    blocks = [
        html.Span("".join(f"{line}\n" for line in group), className=f"dl-diff-{kind}")
        for kind, group in itertools.groupby(file.lines[:max_lines], key=line_kind)
    ]
    left_out = len(file.lines) - max_lines
    return html.Details(
        [
            html.Summary(
                [
                    html.Span(file.path, className="dl-diff-path"),
                    html.Span(f"+{file.added}", className="dl-diff-added-count"),
                    html.Span(f"-{file.removed}", className="dl-diff-removed-count"),
                ]
            ),
            *(html.Div(note, className="dl-diff-file-note") for note in file.notes),
            *([html.Pre(blocks, className="dl-diff-lines")] if blocks else []),
            *(
                [html.Div(f"{left_out:,} more lines not shown", className="dl-diff-file-note")]
                if left_out > 0
                else []
            ),
        ],
        open=True,
        className="dl-diff-file",
    )


def draw_page(
    shown: Shown, data_store: DataStore[...], artifact_store: ArtifactStore[...]
) -> tuple[list[Component], str, int]:
    """
    The page of files `shown` is on (the last, if it is past it), what is said of where it is, and how many pages there are.

    Read through the stores given, the request's own: a run its reader may not see has no artifact to read.
    """
    limit = GitDiffServerSettings().git_diff_read_kb * _KB
    logged = list(
        data_store.fetch_artifacts(
            shown.experiment_id, keys=frozenset({shown.key}), run_ids=frozenset({shown.run_id})
        )
    )
    newest = max(logged, key=lambda artifact: artifact.step or 0, default=None)
    data = artifact_store.read_artifact(AnyUrl(newest.ref), limit=limit) if newest is not None else None
    if data is None:
        return [dmc.Text("This run's diff could not be read", c="dimmed", size="sm")], "", 1
    files = parse_diff(data.decode("utf-8", errors="replace"))
    if not files:
        return [dmc.Text("No changes", c="dimmed", size="sm")], "", 1
    pages = math.ceil(len(files) / shown.files_per_page)
    page = min(shown.page, pages)
    first = (page - 1) * shown.files_per_page
    on_page = files[first : first + shown.files_per_page]
    position = f"Files {first + 1}-{first + len(on_page)} of {len(files)}"
    if len(data) >= limit:
        position += f" (the diff is cut at {limit // _KB:,} KB)"
    return [_file_view(file, shown.max_lines) for file in on_page], position, pages


class GitDiffChart(ChartType[GitDiffSettings, pd.DataFrame, dmc.Stack], frozen=True, extra="forbid"):
    """A run's uncommitted changes as a diff, a page of files at a time."""

    name: typing.ClassVar[str] = "git_diff"

    @typing.override
    @classmethod
    def parameter_type(cls) -> type[GitDiffSettings]:
        return GitDiffSettings

    @typing.override
    @classmethod
    def can_display_artifact(cls, artifact: Artifact) -> bool:
        """A run's uncommitted changes, or any file logged as a diff (`FileKind.DIFF`)."""
        return artifact.key == RUN_CONTEXT_DIFF_KEY or artifact.tags.get(FILE_KIND_TAG) == FileKind.DIFF

    @typing.override
    @classmethod
    def render(cls, parameters: GitDiffSettings, dataframe: pd.DataFrame) -> dmc.Stack:
        return cls.render_in(parameters, dataframe, RenderContext())

    @typing.override
    @classmethod
    def render_in(
        cls, parameters: GitDiffSettings, dataframe: pd.DataFrame, context: RenderContext
    ) -> dmc.Stack:
        runs = _runs(dataframe, parameters.key)
        if not runs:
            return dmc.Stack(
                [
                    dmc.Text(
                        "No run shown logged its uncommitted changes (DLBOARD_CONTEXT_DIFF=true uploads them)",
                        c="dimmed",
                    )
                ]
            )
        instance = _instance_id(parameters, context.chart_id)
        run, (experiment_id, _) = next(iter(runs.items()))
        shown = Shown(
            experiment_id=experiment_id,
            run_id=run,
            key=parameters.key,
            files_per_page=parameters.files_per_page,
            max_lines=parameters.max_lines,
        )
        return dmc.Stack(
            [
                dmc.Group(
                    [
                        dmc.Select(
                            id={"type": _RUN, "instance": instance},
                            data=[{"value": str(run), "label": name} for run, (_, name) in runs.items()],
                            value=str(run),
                            allowDeselect=False,
                            size="xs",
                            w=200,
                            **cast("dict[str, Any]", {"aria-label": "Run"}),
                        ),
                        dmc.Button(
                            "← Previous",
                            id={"type": _PAGE, "instance": instance, "way": _PageWay.PREVIOUS},
                            size="compact-xs",
                            variant="default",
                            disabled=True,
                        ),
                        dmc.Button(
                            "Next →",
                            id={"type": _PAGE, "instance": instance, "way": _PageWay.NEXT},
                            size="compact-xs",
                            variant="default",
                            disabled=True,
                        ),
                        dmc.Text(id={"type": _POSITION, "instance": instance}, size="xs", c="dimmed"),
                    ],
                    gap="xs",
                ),
                # Drawn by the server once mounted, and again for each page or run picked: never in the panel's own read.
                html.Div(id={"type": _BODY, "instance": instance}, className="dl-diff"),
                dash.dcc.Store(id={"type": _SHOWN, "instance": instance}, data=shown.model_dump()),
            ],
            gap="xs",
        )

    @typing.override
    @classmethod
    def data_request(cls, parameters: GitDiffSettings) -> DataRequest:
        # Which runs logged one: a URL each. The diff itself is read by the server, a page at a time, when it is shown.
        return DataRequest(artifacts=frozenset({parameters.key}))

    @typing.override
    @classmethod
    def natural_width(cls, parameters: GitDiffSettings) -> int:
        return parameters.width

    @typing.override
    @classmethod
    def field_column_kinds(cls) -> dict[str, ColumnKind]:
        return {"key": ColumnKind.ARTIFACT}


def plug(app: dash.Dash) -> None:
    """Plugin: registers the chart type, its stylesheet, and the callbacks that pick a run, page and draw."""
    GitDiffChart.register(allow_override=True)
    serve_asset(app, AssetKind.STYLESHEET, _CSS_PATH.name, _CSS_PATH.read_bytes())

    @app.callback(
        dash.Output({"type": _SHOWN, "instance": dash.MATCH}, "data", allow_duplicate=True),
        dash.Input({"type": _RUN, "instance": dash.MATCH}, "value"),
        dash.State({"type": _SHOWN, "instance": dash.MATCH}, "data"),
        prevent_initial_call=True,
    )
    def pick_run(run: str | None, shown: dict[str, Any]) -> dict[str, Any]:
        """A run picked: its diff, from its first page."""
        on_show = Shown.model_validate(shown)
        if run is None or int(run) == on_show.run_id:
            raise PreventUpdate
        return on_show.model_copy(update={"run_id": int(run), "page": 1}).model_dump()

    @app.callback(
        dash.Output({"type": _SHOWN, "instance": dash.MATCH}, "data", allow_duplicate=True),
        dash.Input({"type": _PAGE, "instance": dash.MATCH, "way": dash.ALL}, "n_clicks"),
        dash.State({"type": _SHOWN, "instance": dash.MATCH}, "data"),
        prevent_initial_call=True,
    )
    def turn_page(clicks: list[int | None], shown: dict[str, Any]) -> dict[str, Any]:
        """Previous or Next: the page beside the one on show (Next is disabled on the last)."""
        on_show = Shown.model_validate(shown)
        del clicks
        step = 1 if require_triggered_id(_PageId).way is _PageWay.NEXT else -1
        return on_show.model_copy(update={"page": max(1, on_show.page + step)}).model_dump()

    @app.callback(
        dash.Output({"type": _BODY, "instance": dash.MATCH}, "children"),
        dash.Output({"type": _POSITION, "instance": dash.MATCH}, "children"),
        dash.Output({"type": _PAGE, "instance": dash.MATCH, "way": dash.ALL}, "disabled"),
        dash.Input({"type": _SHOWN, "instance": dash.MATCH}, "data"),
    )
    def draw(shown: dict[str, Any]) -> tuple[list[Component], str, list[bool]]:
        """The page on show, read and drawn here; Previous and Next enabled where there is a page to go to."""
        on_show = Shown.model_validate(shown)
        files, position, pages = draw_page(on_show, get_data_store(), get_artifact_store())
        page = min(on_show.page, pages)
        return files, position, [page <= 1, page >= pages]
