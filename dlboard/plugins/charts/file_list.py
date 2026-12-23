"""A file list with download links: every file logged under one artifact key, or a whole family of keys."""

from __future__ import annotations

import itertools
import typing
import uuid
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

import dash
import dash_mantine_components as dmc
import pandas as pd
from dash import dcc, html
from dash.exceptions import PreventUpdate
from pydantic import BaseModel, Field, NonNegativeInt, model_validator
from pydantic.alias_generators import to_camel

from dlboard import models
from dlboard.serve import AssetKind, artifact_url, get_data_store, serve_asset
from dlboard.serve._grid import NUMERIC, SCORE_FORMATTER, TEXT, ColumnDType, column_def, grid

if typing.TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from dlboard.models import DataStore

_CSS_PATH: Final = Path(__file__).with_name("file_list.css")

_TAG_KEY: Final = "tag"
"""The tag the Lightning logger records what a checkpoint is under: `latest`, `best` or `best_k`."""
_SCORE_KEY: Final = "score"
"""The tag the Lightning logger records a checkpoint's monitored metric value under."""

_GROUP_LABELS: Final = {"latest": "Latest", "best": "Best", "best_k": "Top-k"}
"""What each `_TAG_KEY` value is called in the list. Any other tag value is shown title-cased."""
_GROUP_ORDER: Final = tuple(_GROUP_LABELS.values())
"""The groups people look for first, in this order; any others follow alphabetically."""
_UNTAGGED_GROUP: Final = "Files"


_ROWS_SENT: Final = 500
"""
The most files a list hands the browser whole, which sorts and filters them as fast as it is asked. The rows of a longer
one are read a block at a time as they are paged to (ag-grid's infinite row model): 100,000 files are 14 MB of rows.
"""
_ROWS: Final = "dl-file-list-rows"
"""The grid of a list whose rows are read as they are paged to (`type` of its id)."""
_LISTED: Final = "dl-file-list-listed"
"""The store beside it, of what it lists (`_Listed`)."""


class FileListSettings(BaseModel, frozen=True, extra="forbid", use_attribute_docstrings=True):
    """File list settings: set `key` for one artifact key, or `key_prefix` for every key under it."""

    key: str = Field(default="")
    """One artifact key, e.g. `model.onnx`."""
    key_prefix: str = Field(default="")
    """Every artifact key that starts with this, e.g. `checkpoints/` for all of a run's checkpoints -- including any logged later. Use instead of `key`."""
    page_size: typing.Annotated[int, models.DISPLAY_SECTION] = Field(default=10, ge=1)
    """How many files each page of the list shows."""
    height: typing.Annotated[int, models.DISPLAY_SECTION] = Field(default=300)
    """Unused: the list is paged, so it grows to fit its page instead of scrolling. Kept so charts saved with a height still load."""
    width: typing.Annotated[int, models.DISPLAY_SECTION] = Field(default=560)
    """Overall chart width in px."""

    @model_validator(mode="after")
    def _exactly_one_of_key_and_prefix(self) -> typing.Self:
        if bool(self.key) == bool(self.key_prefix):
            msg = "set exactly one of `key` and `key_prefix`"
            raise ValueError(msg)
        return self

    @property
    def label(self) -> str:
        """What the list is of, for messages."""
        return self.key or self.key_prefix

    @property
    def data_request(self) -> models.DataRequest:
        """The artifacts it lists."""
        return models.DataRequest(
            artifacts=frozenset({self.key} if self.key else ()),
            artifact_prefixes=frozenset({self.key_prefix} if self.key_prefix else ()),
            artifact_reading=models.ArtifactReading.LISTED,
        )

    @property
    def column(self) -> str:
        """The column of the panel's dataframe they are in."""
        asked = self.data_request
        return models.artifact_list_column(asked.artifacts, asked.artifact_prefixes)


class _Column(StrEnum):
    """A column of the list, by its ag-grid field."""

    RUN = "run"
    FILE = "file"
    STEP = "step"
    SCORE = "score"


class _File(typing.NamedTuple):
    """One file of a list."""

    run: str
    name: str
    score: float | None
    group: str
    listed: models.ListedArtifact

    def value(self, column: _Column) -> str | float | None:
        """What the list sorts and filters the file by under `column`."""
        match column:
            case _Column.RUN:
                return self.run
            case _Column.FILE:
                return self.name
            case _Column.STEP:
                return self.listed.step
            case _Column.SCORE:
                return self.score

    def row(self) -> dict[str, Any]:
        """The file as the grid is given it."""
        return {
            _Column.RUN: self.run,
            _Column.FILE: f"[{self.name}]({artifact_url(self.listed)})",
            _Column.STEP: self.listed.step,
            _Column.SCORE: self.score,
            "group": self.group,
            "run_id": self.listed.run_id,
        }


def _files(listed: Iterable[models.ListedArtifact], run_names: Mapping[int, str]) -> list[_File]:
    """Each artifact `listed` as a file of the list, in run then step order."""
    return [
        _File(
            run=run_names.get(artifact.run_id, f"Run {artifact.run_id}"),
            name=artifact.key.rpartition("/")[2],
            score=_score(artifact.tags),
            group=_group_of(artifact.tags),
            listed=artifact,
        )
        for artifact in sorted(listed, key=lambda a: (a.run_id, a.step, a.key))
    ]


def _score(tags: Mapping[str, models.TagValue]) -> float | None:
    try:
        score = tags[_SCORE_KEY]
        return float(score.value if isinstance(score, models.Quantity) else score)
    except (KeyError, ValueError):
        return None


def _group_of(tags: Mapping[str, models.TagValue]) -> str:
    """What kind of file this is, for grouping: a checkpoint's own tag, else the file kind it was logged as."""
    if tag := tags.get(_TAG_KEY):
        tag = models.format_tag_value(tag)
        return _GROUP_LABELS.get(tag, tag.replace("_", " ").title())
    return models.format_tag_value(tags.get(models.FILE_KIND_TAG, "")).title() or _UNTAGGED_GROUP


class _Listed(BaseModel, frozen=True, extra="forbid"):
    """What a list whose rows are read as they are paged to is of: one group of the files of the runs the page draws."""

    settings: FileListSettings
    group: str
    runs: dict[int, dict[int, str]]
    """What each run is called, by its experiment and then its id."""


class _FilterBy(StrEnum):
    """How a filter compares: ag-grid's own names, of the ones the list offers."""

    CONTAINS = "contains"
    EQUALS = "equals"
    LESS_THAN = "lessThan"
    GREATER_THAN = "greaterThan"


_TEXT_FILTERS: Final = (_FilterBy.CONTAINS, _FilterBy.EQUALS)
_NUMBER_FILTERS: Final = (_FilterBy.EQUALS, _FilterBy.LESS_THAN, _FilterBy.GREATER_THAN)


class _Filter(BaseModel, frozen=True, extra="ignore"):
    """What the browser filters a column by, as ag-grid sends it."""

    type: _FilterBy
    filter: float | str

    def keeps(self, value: str | float | None) -> bool:
        """Whether it lets a file of this `value` through; text is told apart by no case, as ag-grid does."""
        match value, self.filter, self.type:
            case str(), wanted, _FilterBy.CONTAINS:
                return str(wanted).lower() in value.lower()
            case str(), wanted, _FilterBy.EQUALS:
                return str(wanted).lower() == value.lower()
            case float() | int(), float() as wanted, _FilterBy.EQUALS:
                return value == wanted
            case float() | int(), float() as wanted, _FilterBy.LESS_THAN:
                return value < wanted
            case float() | int(), float() as wanted, _FilterBy.GREATER_THAN:
                return value > wanted
            case _:
                return False


class _Sort(BaseModel, frozen=True, extra="ignore", alias_generator=to_camel):
    """A column the browser sorts by, as ag-grid sends it."""

    col_id: _Column
    sort: typing.Literal["asc", "desc"]


class _RowsAsked(BaseModel, frozen=True, extra="ignore", alias_generator=to_camel):
    """The rows ag-grid asks for as it is paged, sorted or filtered (`getRowsRequest`), by its own names."""

    start_row: NonNegativeInt
    end_row: NonNegativeInt
    sort_model: tuple[_Sort, ...] = ()
    filter_model: dict[_Column, _Filter] = Field(default_factory=dict)

    def of(self, files: Iterable[_File]) -> dict[str, Any]:
        """The rows asked for of `files`, and how many its filters let through (`getRowsResponse`)."""
        kept = [
            file
            for file in files
            if all(by.keeps(file.value(column)) for column, by in self.filter_model.items())
        ]
        for by in reversed(self.sort_model):  # the first is the one that counts most, so it is sorted by last

            def key(file: _File, column: _Column = by.col_id) -> tuple[bool, str | float]:
                value = file.value(column)
                return value is not None, value if value is not None else 0

            kept.sort(key=key, reverse=by.sort == "desc")
        return {
            "rowData": [file.row() for file in kept[self.start_row : self.end_row]],
            "rowCount": len(kept),
        }


def rows_asked(store: DataStore[...], listed: _Listed, asked: _RowsAsked) -> dict[str, Any]:
    """The rows `asked` for of what is `listed`, read now: a file logged since the list was drawn is in it."""
    request = listed.settings.data_request
    files = [
        file
        for experiment_id, names in listed.runs.items()
        for file in _files(
            store.list_artifacts(
                experiment_id,
                keys=request.artifacts,
                key_prefixes=request.artifact_prefixes,
                run_ids=frozenset(names),
            ),
            names,
        )
        if file.group == listed.group
    ]
    return asked.of(files)


def _run_names(dataframe: pd.DataFrame) -> dict[int, dict[int, str]]:
    """What each run is called, by its experiment and then its id."""
    names: dict[int, dict[int, str]] = {}
    for run in dataframe.drop_duplicates(models.MetricColumn.RUN_ID).to_dict("records"):
        run_id, name = int(run[models.MetricColumn.RUN_ID]), run.get(models.RUN_NAME_COLUMN)
        of = names.setdefault(int(run.get(models.EXPERIMENT_COLUMN, 0)), {})
        of[run_id] = name if isinstance(name, str) else f"Run {run_id}"
    return names


def _grid(
    parameters: FileListSettings, group: str, files: list[_File], runs: dict[int, dict[int, str]]
) -> html.Div:
    """The table of one group's `files`: all of them, or for a long one what they are, to be read as it is paged."""
    paged = len(files) > _ROWS_SENT

    def column(name: _Column, dtype: ColumnDType, extra: dict[str, Any]) -> dict[str, Any]:
        if paged:  # only what `_Filter` answers
            offered = _TEXT_FILTERS if dtype == TEXT else _NUMBER_FILTERS
            extra = extra | {"filterParams": {"filterOptions": offered, "maxNumConditions": 1}}
        return column_def(name, dtype, headerName=name.title(), **extra)

    columns = [
        column(_Column.RUN, TEXT, {"flex": 1}),
        column(_Column.FILE, TEXT, {"cellRenderer": "markdown", "flex": 2}),
        column(_Column.STEP, NUMERIC, {"width": 90}),
    ]
    if any(file.score is not None for file in files):
        columns.append(column(_Column.SCORE, NUMERIC, {"valueFormatter": SCORE_FORMATTER, "width": 100}))
    options = {
        "pagination": True,
        "paginationPageSize": parameters.page_size,
        "paginationPageSizeSelector": sorted({parameters.page_size, 10, 25, 50}),
        "domLayout": "autoHeight",
    }
    if not paged:
        rows = [file.row() for file in files]
        return html.Div(
            grid(columnDefs=columns, rowData=rows, dashGridOptions=options, class_name="dl-file-list")
        )
    instance = uuid.uuid4().hex
    listed = _Listed(settings=parameters, group=group, runs=runs)
    return html.Div(
        [
            dcc.Store(id={"type": _LISTED, "instance": instance}, data=listed.model_dump(mode="json")),
            grid(
                id={"type": _ROWS, "instance": instance},
                columnDefs=columns,
                rowModelType="infinite",
                dashGridOptions=options,
                class_name="dl-file-list",
            ),
        ]
    )


def _group_tab(group: str, count: int) -> dmc.TabsTab:
    return dmc.TabsTab(
        dmc.Group([group, dmc.Badge(str(count), variant="light", size="xs")], gap=6, wrap="nowrap"),
        value=group,
    )


class FileListChart(models.ChartType[FileListSettings, pd.DataFrame, dmc.Stack], frozen=True, extra="forbid"):
    """
    Files logged as artifacts (checkpoints, ...) by run and step, each with a download link.

    Paged and sortable, and split by what each file is -- for checkpoints the Lightning logger's own
    tags: the latest one, the best, the top-k kept -- so a long run's files stay findable.
    """

    name: typing.ClassVar[str] = "files"

    @typing.override
    @classmethod
    def parameter_type(cls) -> type[FileListSettings]:
        return FileListSettings

    @typing.override
    @classmethod
    def can_display_artifact(cls, artifact: models.Artifact) -> bool:
        """Files: what was logged with a file kind (`models.FILE_KIND_TAG`), whatever kinds a later client adds."""
        return models.FILE_KIND_TAG in artifact.tags

    @typing.override
    @classmethod
    def render(cls, parameters: FileListSettings, dataframe: pd.DataFrame) -> dmc.Stack:
        column = parameters.column
        logged = dataframe[column].dropna() if column in dataframe.columns else ()
        runs = _run_names(dataframe)
        named = {run: name for of in runs.values() for run, name in of.items()}
        files = _files(itertools.chain.from_iterable(logged), named)
        if not files:
            return dmc.Stack([dmc.Text(f"No artifacts logged for '{parameters.label}'", c="dimmed")])

        by_group: dict[str, list[_File]] = {}
        for file in files:
            by_group.setdefault(file.group, []).append(file)
        groups = sorted(
            by_group, key=lambda g: (_GROUP_ORDER.index(g) if g in _GROUP_ORDER else len(_GROUP_ORDER), g)
        )
        if len(groups) == 1:
            return dmc.Stack([_grid(parameters, groups[0], files, runs)], gap="xs")
        return dmc.Stack(
            dmc.Tabs(
                [
                    dmc.TabsList([_group_tab(group, len(by_group[group])) for group in groups]),
                    *(
                        dmc.TabsPanel(_grid(parameters, group, by_group[group], runs), value=group, pt="xs")
                        for group in groups
                    ),
                ],
                value=groups[0],
                # Only the tab being looked at is built: each is its own table.
                keepMounted=False,
            ),
            gap="xs",
        )

    @typing.override
    @classmethod
    def data_request(cls, parameters: FileListSettings) -> models.DataRequest:
        return parameters.data_request

    @typing.override
    @classmethod
    def natural_width(cls, parameters: FileListSettings) -> int:
        return parameters.width

    @typing.override
    @classmethod
    def field_column_kinds(cls) -> dict[str, models.ColumnKind]:
        return {"key": models.ColumnKind.ARTIFACT}


def plug(app: dash.Dash) -> None:
    """Plugin: registers the chart type, the callback that reads a long list's rows, and its stylesheet, from this app only."""
    FileListChart.register(allow_override=True)
    serve_asset(app, AssetKind.STYLESHEET, _CSS_PATH.name, _CSS_PATH.read_bytes())

    @app.callback(
        dash.Output({"type": _ROWS, "instance": dash.MATCH}, "getRowsResponse"),
        dash.Input({"type": _ROWS, "instance": dash.MATCH}, "getRowsRequest"),
        dash.State({"type": _LISTED, "instance": dash.MATCH}, "data"),
        prevent_initial_call=True,
    )
    def read_rows(asked: dict[str, Any] | None, listed: dict[str, Any]) -> dict[str, Any]:
        """The rows a long list is paged to, or sorted or filtered to."""
        if asked is None:
            raise PreventUpdate
        return rows_asked(get_data_store(), _Listed.model_validate(listed), _RowsAsked.model_validate(asked))
