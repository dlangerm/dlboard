"""A file list with download links: every file logged under one artifact key, or a whole family of keys."""

from __future__ import annotations

import itertools
import typing
from pathlib import Path
from typing import Any, Final

import dash_mantine_components as dmc
import pandas as pd
from pydantic import BaseModel, Field, model_validator

from dlboard import models
from dlboard.plugins.charts._artifact_tags import parse_tags
from dlboard.plugins.charts._left_out import cut_note, newest_that_fit
from dlboard.plugins.charts.table_chart import TableLimitSettings
from dlboard.serve import AssetKind, serve_asset
from dlboard.serve._grid import NUMERIC, SCORE_FORMATTER, TEXT, column_def, grid

if typing.TYPE_CHECKING:
    import dash
    import dash_ag_grid as dag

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


def _file_rows(parameters: FileListSettings, dataframe: pd.DataFrame) -> list[dict[str, Any]]:
    """One row per logged file, in run then step order, from the wide per-key columns of a panel dataframe."""
    keys = models.artifact_keys_in(
        dataframe.columns, parameters.key or parameters.key_prefix, prefix=bool(parameters.key_prefix)
    )
    rows: list[dict[str, Any]] = []
    for key in keys:
        column, tags_column = models.artifact_column(key), models.artifact_tags_column(key)
        # Only the file's own columns: a family of keys is a column each, and a row of every one of them per file made
        # a list of 10,000 checkpoints take 17 s to draw.
        own = [
            models.MetricColumn.RUN_ID,
            models.MetricColumn.STEP,
            column,
            tags_column,
            models.RUN_NAME_COLUMN,
        ]
        for file in dataframe.loc[
            dataframe[column].notna(), [c for c in own if c in dataframe.columns]
        ].to_dict("records"):
            tags = parse_tags(file.get(tags_column))
            run_id = int(file[models.MetricColumn.RUN_ID])
            run_name = file.get(models.RUN_NAME_COLUMN)
            rows.append(
                {
                    "run": run_name if isinstance(run_name, str) else f"Run {run_id}",
                    "file": f"[{key.rpartition('/')[2]}]({file[column]})",
                    "step": int(file[models.MetricColumn.STEP]),
                    "score": _score(tags),
                    "group": _group_of(tags),
                    "run_id": run_id,
                }
            )
    return sorted(rows, key=lambda row: (row["run_id"], row["step"], row["file"]))


def _score(tags: dict[str, models.TagValue]) -> float | None:
    try:
        score = tags[_SCORE_KEY]
        return float(score.value if isinstance(score, models.Quantity) else score)
    except (KeyError, ValueError):
        return None


def _group_of(tags: dict[str, models.TagValue]) -> str:
    """What kind of file this is, for grouping: a checkpoint's own tag, else the file kind it was logged as."""
    if tag := tags.get(_TAG_KEY):
        tag = models.format_tag_value(tag)
        return _GROUP_LABELS.get(tag, tag.replace("_", " ").title())
    return models.format_tag_value(tags.get(models.FILE_KIND_TAG, "")).title() or _UNTAGGED_GROUP


def _grid(rows: list[dict[str, Any]], *, page_size: int) -> dag.AgGrid:
    has_scores = any(row["score"] is not None for row in rows)
    return grid(
        columnDefs=[
            column_def("run", TEXT, headerName="Run", flex=1),
            column_def("file", TEXT, headerName="File", cellRenderer="markdown", flex=2),
            column_def("step", NUMERIC, headerName="Step", width=90),
            *(
                [column_def("score", NUMERIC, headerName="Score", valueFormatter=SCORE_FORMATTER, width=100)]
                if has_scores
                else []
            ),
        ],
        rowData=rows,
        dashGridOptions={
            "pagination": True,
            "paginationPageSize": page_size,
            "paginationPageSizeSelector": sorted({page_size, 10, 25, 50}),
            "domLayout": "autoHeight",
        },
        class_name="dl-file-list",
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
        rows = _file_rows(parameters, dataframe)
        if not rows:
            return dmc.Stack([dmc.Text(f"No artifacts logged for '{parameters.label}'", c="dimmed")])

        # Every file goes to the browser, so there are at most as many as a table has rows.
        run_ids = pd.Series([row["run_id"] for row in rows])
        shown = newest_that_fit(run_ids, TableLimitSettings().max_table_rows)
        notes = cut_note(dataframe, run_ids, shown, unit="files", setting="DLBOARD_MAX_TABLE_ROWS")
        rows = [*itertools.compress(rows, shown)]

        by_group: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            by_group.setdefault(row["group"], []).append(row)
        groups = sorted(
            by_group, key=lambda g: (_GROUP_ORDER.index(g) if g in _GROUP_ORDER else len(_GROUP_ORDER), g)
        )
        if len(groups) == 1:
            return dmc.Stack([_grid(rows, page_size=parameters.page_size), *notes], gap="xs")
        return dmc.Stack(
            [
                dmc.Tabs(
                    [
                        dmc.TabsList([_group_tab(group, len(by_group[group])) for group in groups]),
                        *(
                            dmc.TabsPanel(
                                _grid(by_group[group], page_size=parameters.page_size), value=group, pt="xs"
                            )
                            for group in groups
                        ),
                    ],
                    value=groups[0],
                    # Only the tab being looked at is built: each is its own table.
                    keepMounted=False,
                ),
                *notes,
            ],
            gap="xs",
        )

    @typing.override
    @classmethod
    def data_request(cls, parameters: FileListSettings) -> models.DataRequest:
        return models.DataRequest(
            artifacts=frozenset({parameters.key} if parameters.key else ()),
            artifact_prefixes=frozenset({parameters.key_prefix} if parameters.key_prefix else ()),
        )

    @typing.override
    @classmethod
    def natural_width(cls, parameters: FileListSettings) -> int:
        return parameters.width

    @typing.override
    @classmethod
    def field_column_kinds(cls) -> dict[str, models.ColumnKind]:
        return {"key": models.ColumnKind.ARTIFACT}


def plug(app: dash.Dash) -> None:
    """Plugin: registers the chart type, and serves its stylesheet from this app only via `serve_asset`."""
    FileListChart.register(allow_override=True)
    serve_asset(app, AssetKind.STYLESHEET, _CSS_PATH.name, _CSS_PATH.read_bytes())
