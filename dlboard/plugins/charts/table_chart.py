"""
A data table over a panel's metrics, hyperparameters and artifacts.

What a row is (`TableRows`) and what the columns show (`show_metrics`, `show_hparams`, `show_artifacts`) are
settings of their own, so one table can be any of the shapes people ask for:
- one row per run (the default): each run's hyperparameters beside its latest value of each metric -- the same
  shape as the experiment page's Runs table -- and its latest artifact under each key shown, with the tags.
- one row per value of a metric (`row_field`: `step`, `epoch`, ...): of each run in turn, or with the runs
  side by side (`spread_by_run`), a column group each. A metric logged less often than the row field belongs to
  the latest value before it, so an artifact logged mid-epoch is in that epoch's row.
- one row per logged artifact, with its tags as columns to sort and filter by -- for finding a sample among hundreds.

A run is named and colored as it is in the charts and the Runs table, and the grid keeps its sort and filters
(and page) when a live update redraws it: see `_table`.
"""

from __future__ import annotations

import hashlib
import json
import re
import typing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import dash
import pandas as pd
from dash import MATCH, Input, Output, State, dcc, html
from pydantic import BaseModel, PositiveInt
from pydantic_settings import BaseSettings, SettingsConfigDict

from dlboard.models import (
    ARTIFACT_COLUMN_PREFIX,
    DEFAULT_RENDER_CONTEXT,
    EXPERIMENT_COLUMN,
    HPARAM_COLUMN_PREFIX,
    RUN_NAME_COLUMN,
    ChartType,
    ColumnKind,
    DataRequest,
    KeyPatterns,
    MetricColumn,
    MetricReduction,
    MetricReductions,
    OverlayKey,
    Quantity,
    RenderContext,
    TagValue,
    artifact_column,
    artifact_display_name,
    artifact_fname_column,
    artifact_keys_in,
    artifact_tags_column,
    is_inlineable_artifact,
    literal_prefix,
    overlay_key,
)
from dlboard.plugins.charts._artifact_tags import format_tags, parse_tags
from dlboard.plugins.charts._layers import DrawnLayer, drawn_layers, layer_label, overlay_keys_of
from dlboard.plugins.charts._picture_viewer import (
    LayerDefault,
    ViewerIds,
    enlarged_view,
    layered_chart_attributes,
    serve_picture_viewer,
)
from dlboard.plugins.charts._table_settings import Aggregate, TableChartSettings, TableRows
from dlboard.serve import AssetKind, ClientsideScript, series_swatch_class, serve_asset
from dlboard.serve._grid import (
    DEFAULT_TABLE_FONT_SIZE,
    NUMERIC,
    TEXT,
    column_def,
    grid,
    infer_column_dtype,
)

_IDENTITY_COLS = frozenset({MetricColumn.RUN_ID, RUN_NAME_COLUMN, EXPERIMENT_COLUMN})
_BOOKKEEPING_COLS = frozenset({*MetricColumn, RUN_NAME_COLUMN, EXPERIMENT_COLUMN})
_NOT_METRIC_PREFIXES: typing.Final = (HPARAM_COLUMN_PREFIX, ARTIFACT_COLUMN_PREFIX)

_GRID_TYPE: typing.Final = "dl-table-chart"
"""The `type` of a table chart's grid id (`{"type": ..., "chart": <chart id>}`), for its page-restoring callback."""


class TableLimitSettings(BaseSettings):
    """`DLBOARD_*` environment variables bounding how many rows one table chart shows."""

    model_config = SettingsConfigDict(env_prefix="DLBOARD_")

    max_table_rows: PositiveInt = 5000
    """
    A table with a row per value of a field (a row per step, say) that would have more rows than this is not drawn: it
    says how many, and to show a row per run or a coarser field instead (#364). Every row goes to the browser, so a
    row per step of a long run is megabytes.
    """


_ARTIFACT_FIELD: typing.Final = "artifact"
"""The field of an artifact's link in a table of artifacts; a tag's is this and `__tag__` and its name."""

ARTIFACT_RENDERER: typing.Final = "DlboardArtifactLink"
"""The cell renderer of an artifact's link (`table_chart_cells.js`): a thumbnail with its layers drawn over it, or a file's name."""
_LINK_SUFFIX: typing.Final = "__link"
"""What a link's field is followed by for the field that holds what the renderer draws it from (`_ArtifactLink`)."""

VIEWER_IDS: typing.Final = ViewerIds("table-chart")
"""The ids of a table chart's enlarged view, which a thumbnail clicked opens."""
_SHOWN_TYPE: typing.Final = "table-chart-shown"
"""The `type` of the store of the picture a table's enlarged view shows (`_ShownPicture`), set by the thumbnail clicked."""

_PICK_A_COLUMN: typing.Final = "Nothing is shown yet. Pick a metric, hyperparameter or artifact in this chart's settings to see its values."
"""What a table says where its values would be, when a new table has nothing picked yet."""

_ROW_ID_FIELD: typing.Final = "_row_id"
_SWATCH_FIELD: typing.Final = "_swatch"
"""A row's identity and a run's swatch class, as fields of its own: dash-ag-grid's JS-string parser has no `String(...)`."""

_PAGE_JS = ClientsideScript(Path(__file__).with_name("table_chart_page.js"))
_VIEW_PICTURE_JS = ClientsideScript(Path(__file__).with_name("table_chart_view_picture.js"))
_VIEW_LAYERS_JS = ClientsideScript(Path(__file__).with_name("table_chart_view_layers.js"))
_CSS_PATH = Path(__file__).with_name("table_chart.css")
_CELLS_PATH = Path(__file__).with_name("table_chart_cells.js")

_THUMBNAIL_ROW_HEIGHT: typing.Final = 64
"""A row tall enough for an image thumbnail (`table_chart.css` fits the image to it), when the table has any."""


def _instance_id(parameters: TableChartSettings, chart_id: str) -> str:
    """
    A table's id for its enlarged view's components, one per chart *and* per settings.

    The settings are part of it, as they are of an image chart's (`image_series._instance_id`): the editor's preview of a
    chart is drawn beside it, and Dash cannot resolve a `MATCH` callback with two components under one id.
    """
    raw = json.dumps([chart_id, parameters.model_dump(mode="json")], sort_keys=True)
    return hashlib.shake_256(raw.encode()).hexdigest(8)


def _table(
    column_defs: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    *,
    parameters: TableChartSettings,
    context: RenderContext,
    layers: dict[str, LayerDefault] | None = None,
) -> html.Div:
    """
    A grid of `rows` (each carrying its own `_ROW_ID_FIELD`) that keeps its sort and filters across redraws.

    A live update replaces the whole chart, so Dash would mount a fresh grid. It is named by the chart's
    own id and persisted per session (keyed by its columns, so a table of other columns starts clean),
    and `table_chart_page.js` puts it back on its page.

    A table with pictures (`layers`, the layers drawn over them, which may be none) has rows tall enough for a thumbnail,
    and opens a picture clicked in its enlarged view (`_picture_viewer.py`), as an image chart does.
    """
    leaf_fields: list[str] = [
        leaf["field"] for column in column_defs for leaf in column.get("children", [column])
    ]
    font_size = f"{parameters.font_size}px" if parameters.font_size else DEFAULT_TABLE_FONT_SIZE
    table = grid(
        id={"type": _GRID_TYPE, "chart": context.chart_id},
        columnDefs=column_defs,
        rowData=rows,
        # Many columns scroll sideways rather than squeezing, and every column can be filtered in place.
        defaultColDef={"minWidth": 100, "floatingFilter": True},
        columnSize="responsiveSizeToFit",
        # Keeps a row (and so its selection, were it selectable) the same row as its data changes.
        getRowId=f"params.data.{_ROW_ID_FIELD}",
        # `getRowId` and a run's swatch `cellClass` are JS expression strings -- dash-ag-grid silently
        # no-ops any string-valued JS prop unless this is set. Safe here: every such string is static and
        # written by us, never derived from user/request data.
        dangerously_allow_code=True,
        persistence=hashlib.blake2b("\0".join(leaf_fields).encode(), digest_size=5).hexdigest(),
        persisted_props=["columnState", "filterModel"],
        persistence_type="session",
        dashGridOptions={
            "pagination": True,
            "paginationPageSize": parameters.page_size,
            "paginationPageSizeSelector": sorted({parameters.page_size, 20, 50, 100}),
            "domLayout": "autoHeight",
            # A metric is free to be named `a.b`; ag-grid would otherwise read it as the field `b` of `a`.
            "suppressFieldDotNotation": True,
            **({"rowHeight": _THUMBNAIL_ROW_HEIGHT} if layers is not None else {}),
        },
        font_size=font_size,
        class_name="dl-table-chart",
    )
    if layers is None:
        return html.Div(table)
    instance = _instance_id(parameters, context.chart_id)
    return html.Div(
        [
            table,
            dcc.Store(id={"type": _SHOWN_TYPE, "instance": instance}),
            # Titled by the picture on show, whose column it is.
            enlarged_view(VIEWER_IDS, instance, "", has_legend=bool(layers), steps=False),
        ],
        className="dl-layered-chart",
        **layered_chart_attributes(instance, context.viewer_state_key, layers),
    )


def _message_table(text: str, parameters: TableChartSettings, context: RenderContext) -> html.Div:
    return _table(
        [column_def("message", TEXT)],
        [{"message": text, _ROW_ID_FIELD: "message"}],
        parameters=parameters,
        context=context,
    )


def _run_names(dataframe: pd.DataFrame) -> dict[int, str]:
    """Each run's display name, for the runs the dataframe carries one for."""
    if RUN_NAME_COLUMN not in dataframe.columns:
        return {}
    named = dataframe.dropna(subset=[RUN_NAME_COLUMN]).drop_duplicates(subset=[MetricColumn.RUN_ID])
    return {
        int(run_id): str(name)
        for run_id, name in zip(named[MetricColumn.RUN_ID], named[RUN_NAME_COLUMN], strict=True)
    }


def _records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    """`frame`'s rows as plain dicts, a gap being `None` rather than NaN."""
    return typing.cast(
        "list[dict[str, Any]]", frame.astype(object).where(frame.notna(), None).to_dict(orient="records")
    )


def _run_column() -> dict[str, Any]:
    """The column naming each row's run, with its chart color as a dot before the name."""
    return {
        "field": RUN_NAME_COLUMN,
        "headerName": "Run",
        "pinned": "left",
        "sortable": True,
        "filter": True,
        "minWidth": 140,
        # Each run's chart color as a dot before its name, so the table matches the charts and the Runs table.
        "cellClass": {"function": f"params.data.{_SWATCH_FIELD}"},
    }


def _run_cells(run_id: int, names: dict[int, str]) -> dict[str, Any]:
    """What every row of a run carries: its name, swatch and row identity (the last is the caller's to refine)."""
    return {
        MetricColumn.RUN_ID: run_id,
        RUN_NAME_COLUMN: names.get(run_id, f"Run {run_id}"),
        _SWATCH_FIELD: series_swatch_class(run_id),
    }


def _column_group(title: str, columns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`columns` under a `title` header, or nothing at all if there are none."""
    return [{"headerName": title, "children": columns}] if columns else []


def _markdown_text(text: str) -> str:
    """`text` as a literal in a Markdown link label: a file name is whatever the client logged it as."""
    return re.sub(r"([\\\[\]()*_`<>!])", r"\\\1", text)


class _ArtifactCells(typing.NamedTuple):
    """The cells one artifact adds to a row: its link (as text, and as what the browser draws it from), then one per tag."""

    cells: dict[str, Any]
    tag_titles: dict[str, str]
    """The header of each tag's field in `cells` (a tag measured in a unit is shown in its base one)."""
    thumbnail: bool


def _tag_cell(value: TagValue) -> tuple[bool | float | str, str]:
    """A tag as a cell that sorts and filters as what it is, and the unit to add to its header."""
    if isinstance(value, Quantity):
        return value.base_value, f" ({value.base_unit})"
    return value, ""


class _ShownPicture(BaseModel, frozen=True, extra="forbid"):
    """A picture in a cell, as its thumbnail draws it and the enlarged view shows it (`_picture_viewer.js`'s `show`)."""

    href: str
    layers: list[DrawnLayer]
    """The layers logged beside it at the same step, bottom first."""
    title: str
    """The key it was logged under, as its column is titled."""
    run: str
    swatch: str
    """The run's color, as the class its name is marked with."""
    step: int | None
    tags: dict[str, str]
    """Its tags, each as it is shown."""


class _ArtifactLink(BaseModel, frozen=True, extra="forbid"):
    """What `ARTIFACT_RENDERER` draws an artifact's cell from: a thumbnail of a picture, or a link to download a file."""

    href: str
    name: str
    """The file name it was logged with."""
    picture: _ShownPicture | None
    """What is shown of it, for a picture a browser shows inline; nothing for any other file."""


def _artifact_cells(field: str, row: pd.Series[Any], key: str, source: _Source) -> _ArtifactCells:
    """
    The cells the artifact under `key` in a panel-dataframe `row` adds, its link in `field` and each tag in its own.

    An image a browser shows inline is a thumbnail that opens in the table's enlarged view, with the layers that were
    logged beside it at the same step drawn over it; any other file is a link to download it, named by the file name it
    was logged with. The link is a Markdown text, which is what the column sorts and filters by, and `_LINK_SUFFIX`'s
    field beside it, which is what `ARTIFACT_RENDERER` draws it from.
    """
    url = row[artifact_column(key)]
    logged_name = row.get(artifact_fname_column(key))
    name = logged_name if isinstance(logged_name, str) else key.rpartition("/")[2]
    thumbnail = is_inlineable_artifact(name)
    label = _markdown_text(name)
    raw_tags = row.get(artifact_tags_column(key))
    run_id, step = int(row[MetricColumn.RUN_ID]), row.get(MetricColumn.STEP)
    picture = (
        _ShownPicture(
            href=url,
            layers=drawn_layers(row.to_dict(), source.layer_keys(key)),
            title=artifact_display_name(key),
            run=source.names.get(run_id, f"Run {run_id}"),
            swatch=series_swatch_class(run_id),
            step=None if pd.isna(step) else int(step),
            tags=format_tags(raw_tags),
        )
        if thumbnail
        else None
    )
    cells: dict[str, Any] = {
        field: f"[![{label}]({url})]({url})" if thumbnail else f"[{label}]({url})",
        f"{field}{_LINK_SUFFIX}": _ArtifactLink(href=url, name=name, picture=picture).model_dump(mode="json"),
    }
    tag_titles: dict[str, str] = {}
    for tag, value in parse_tags(raw_tags).items():
        tag_field = f"{field}__tag__{tag}"
        cells[tag_field], unit = _tag_cell(value)
        tag_titles[tag_field] = f"{tag}{unit}"
    return _ArtifactCells(cells, tag_titles, thumbnail)


def _artifact_columns(
    field: str, title: str, tag_titles: dict[str, str], rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The columns for an artifact's link, `title`d, and its tags (those `tag_titles` names, in order)."""
    return [
        column_def(field, TEXT, headerName=title, cellRenderer=ARTIFACT_RENDERER, minWidth=160),
        *(
            column_def(tag_field, infer_column_dtype(rows, tag_field), headerName=tag_title)
            for tag_field, tag_title in tag_titles.items()
        ),
    ]


class _Columns(typing.NamedTuple):
    """What a table shows, as names in the panel's dataframe (the artifacts by key)."""

    metrics: list[str]
    hparams: list[str]
    artifacts: list[str]


@dataclass(frozen=True)
class _Source:
    """What a table is drawn from: the panel's dataframe, in step order, and what of it the settings pick out."""

    parameters: TableChartSettings
    context: RenderContext
    ordered: pd.DataFrame
    columns: _Columns
    names: dict[int, str]

    def layer_keys(self, key: str) -> list[str]:
        """The overlays the dataframe has for the picture under `key`: the layers drawn over it wherever it is shown."""
        return overlay_keys_of(key, self.ordered.columns)

    def layer_defaults(self) -> dict[str, LayerDefault]:
        """The layers over every picture shown, each drawn as logged and called by its name, for the legend (`_picture_viewer.py`)."""
        return {
            layer: LayerDefault(label=layer_label(layer, key))
            for key in self.columns.artifacts
            for layer in self.layer_keys(key)
        }

    def latest_artifacts(self, key: str, by: list[str]) -> pd.DataFrame:
        """The last row logging an artifact under `key` of each group `by` names."""
        return self.ordered.loc[self.ordered[artifact_column(key)].notna()].groupby(by).tail(1)


def _selected_columns(parameters: TableChartSettings, dataframe: pd.DataFrame) -> _Columns:
    """The metrics, hyperparameters and artifact keys the settings pick out of what `dataframe` has."""
    columns = list(dataframe.columns)
    hparam_keys = [
        c.removeprefix(HPARAM_COLUMN_PREFIX) for c in columns if c.startswith(HPARAM_COLUMN_PREFIX)
    ]
    metric_cols = [
        c for c in columns if c not in _BOOKKEEPING_COLS and not c.startswith(_NOT_METRIC_PREFIXES)
    ]
    # `step` and the like are a metric to ask for by name, never what `*` stands for.
    bookkeeping = [c for c in MetricColumn if c in columns and c not in _IDENTITY_COLS]
    match parameters.rows:
        case TableRows.RUN:
            has_a_column_of_its_own = set[str]()
        case TableRows.FIELD:
            has_a_column_of_its_own = {parameters.row_field}
        case TableRows.ARTIFACT:
            has_a_column_of_its_own = {MetricColumn.STEP}
    metrics = KeyPatterns(tuple(parameters.show_metrics)).select(
        [*metric_cols, *bookkeeping], reserved=bookkeeping
    )
    artifacts = KeyPatterns(tuple(parameters.show_artifacts)).select(
        artifact_keys_in(columns, "", prefix=True)
    )
    return _Columns(
        metrics=[m for m in metrics if m not in has_a_column_of_its_own],
        hparams=[
            f"{HPARAM_COLUMN_PREFIX}{k}"
            for k in KeyPatterns(tuple(parameters.show_hparams)).select(hparam_keys)
        ],
        # An overlay of a picture that is shown is drawn over it, not a column of its own.
        artifacts=[
            key
            for key in artifacts
            if (overlay := OverlayKey.parse(key)) is None or overlay.image_key not in artifacts
        ],
    )


def _pandas_aggregate(aggregate: Aggregate) -> str:
    match aggregate:
        case Aggregate.LATEST:
            return "last"
        case Aggregate.FIRST:
            return "first"
        case Aggregate.MIN:
            return "min"
        case Aggregate.MAX:
            return "max"
        case Aggregate.MEAN:
            return "mean"


def _reduce(source: _Source, by: list[str], columns: _Columns) -> pd.DataFrame:
    """
    One row per distinct `by`, in that order: each of `columns`' metrics reduced as the settings say, each hyperparameter as is.

    A reduction skips gaps, so a metric logged less often than the others (a per-epoch one) is its own latest
    value in a run's row, not blank because the run's last step did not log it.
    """
    reduce = _pandas_aggregate(source.parameters.aggregate)
    reducers = {
        # A metric that is not a number (a timestamp, say) has no mean or minimum worth showing.
        **{
            c: reduce if pd.api.types.is_numeric_dtype(source.ordered[c]) else "last" for c in columns.metrics
        },
        **dict.fromkeys(columns.hparams, "last"),
    }
    grouped = source.ordered.groupby(by)
    return grouped.agg(reducers).reset_index() if reducers else grouped.size().reset_index()[by]


def _render_by_group(source: _Source) -> html.Div:
    """A row per run, or per value of the row field of each run: the reduction of what the run logged for it."""
    parameters, columns = source.parameters, source.columns
    by = [MetricColumn.RUN_ID, *([parameters.row_field] if parameters.rows is TableRows.FIELD else [])]
    rows: dict[tuple[Any, ...], dict[str, Any]] = {}
    for record in _records(_reduce(source, by, columns)):
        group = tuple(record[c] for c in by)
        rows[group] = {
            **record,
            **_run_cells(int(record[MetricColumn.RUN_ID]), source.names),
            _ROW_ID_FIELD: "/".join(map(str, group)),
        }

    artifacts: list[tuple[str, dict[str, str]]] = []
    thumbnails = False
    for key in columns.artifacts:
        field = artifact_column(key)
        tag_titles: dict[str, str] = {}
        for _, artifact in source.latest_artifacts(key, by).iterrows():
            found = _artifact_cells(field, artifact, key, source)
            if (row := rows.get(tuple(artifact[c] for c in by))) is not None:
                row.update(found.cells)
            tag_titles |= found.tag_titles
            thumbnails |= found.thumbnail
        artifacts.append((key, tag_titles))

    shown = [*columns.metrics, *(artifact_column(key) for key, _ in artifacts)]
    if parameters.rows is TableRows.FIELD and shown:
        # A value of the row field that none of what is shown was logged under (another chart's metric) is no row.
        rows = {
            group: row for group, row in rows.items() if any(row.get(field) is not None for field in shown)
        }
    records = list(rows.values())

    artifact_title = "Latest" if parameters.rows is TableRows.RUN else "Artifact"
    column_defs = [
        _run_column(),
        *(
            [
                column_def(
                    parameters.row_field, infer_column_dtype(records, parameters.row_field), pinned="left"
                )
            ]
            if parameters.rows is TableRows.FIELD
            else []
        ),
        *_column_group(
            "Hyperparameters",
            [
                column_def(c, infer_column_dtype(records, c), headerName=c.removeprefix(HPARAM_COLUMN_PREFIX))
                for c in columns.hparams
            ],
        ),
        *_column_group(
            f"Metrics ({parameters.aggregate.value})",
            [column_def(c, infer_column_dtype(records, c)) for c in columns.metrics],
        ),
        *(
            group
            for key, tag_titles in artifacts
            for group in _column_group(
                artifact_display_name(key),
                _artifact_columns(artifact_column(key), artifact_title, tag_titles, records),
            )
        ),
    ]
    return _table(
        column_defs,
        records,
        parameters=parameters,
        context=source.context,
        layers=source.layer_defaults() if thumbnails else None,
    )


def _render_spread_by_run(source: _Source) -> html.Div:
    """A row per value of the row field, with a column group for each run: what that run logged for it."""
    parameters, columns = source.parameters, source.columns
    by = [parameters.row_field, MetricColumn.RUN_ID]

    def cell(run_id: int, field: str) -> str:
        return f"{run_id}::{field}"

    rows: dict[Any, dict[str, Any]] = {}
    for record in _records(_reduce(source, by, columns._replace(hparams=[]))):
        value = record[parameters.row_field]
        row = rows.setdefault(value, {parameters.row_field: value, _ROW_ID_FIELD: str(value)})
        for metric in columns.metrics:
            row[cell(int(record[MetricColumn.RUN_ID]), metric)] = record[metric]

    thumbnails = False
    for key in columns.artifacts:
        field = artifact_column(key)
        for _, artifact in source.latest_artifacts(key, by).iterrows():
            # A run's value of the row field is not an artifact's tags to compare: only its link is shown.
            found = _artifact_cells(field, artifact, key, source)
            if (row := rows.get(artifact[parameters.row_field])) is not None:
                run_field = cell(int(artifact[MetricColumn.RUN_ID]), field)
                row[run_field] = found.cells[field]
                row[f"{run_field}{_LINK_SUFFIX}"] = found.cells[f"{field}{_LINK_SUFFIX}"]
            thumbnails |= found.thumbnail

    # A value of the row field that nothing shown was logged under (another chart's metric) is no row.
    records = [
        row
        for row in rows.values()
        if any(
            value is not None
            for field, value in row.items()
            if field not in {parameters.row_field, _ROW_ID_FIELD}
        )
    ]
    column_defs: list[dict[str, Any]] = [
        column_def(
            parameters.row_field,
            infer_column_dtype(records, parameters.row_field),
            pinned="left",
            minWidth=100,
        )
    ]
    for run_id in sorted({int(run_id) for run_id in source.ordered[MetricColumn.RUN_ID]}):
        leaves = [
            column_def(
                cell(run_id, metric), infer_column_dtype(records, cell(run_id, metric)), headerName=metric
            )
            for metric in columns.metrics
        ] + [
            column_def(
                cell(run_id, artifact_column(key)),
                TEXT,
                headerName=artifact_display_name(key),
                cellRenderer=ARTIFACT_RENDERER,
                minWidth=160,
            )
            for key in columns.artifacts
        ]
        header = {
            "headerName": source.names.get(run_id, f"Run {run_id}"),
            "headerClass": series_swatch_class(run_id),
        }
        # One value per run is the run's own column; more are grouped under it.
        column_defs.append({**leaves[0], **header} if len(leaves) == 1 else {**header, "children": leaves})
    return _table(
        column_defs,
        records,
        parameters=parameters,
        context=source.context,
        layers=source.layer_defaults() if thumbnails else None,
    )


def _render_artifact_rows(source: _Source) -> html.Div:
    """A row per logged artifact, beside what its run logged at the same step."""
    parameters, columns = source.parameters, source.columns
    rows: list[dict[str, Any]] = []
    tag_titles: dict[str, str] = {}
    thumbnails = False
    for key in columns.artifacts:
        logged = source.ordered.loc[source.ordered[artifact_column(key)].notna()]
        beside_cols = [*columns.metrics, *columns.hparams]
        # (A frame with no columns has no records, not an empty one per row.)
        beside: list[dict[str, Any]] = _records(logged[beside_cols]) if beside_cols else [{}] * len(logged)
        for (_, artifact), values in zip(logged.iterrows(), beside, strict=True):
            found = _artifact_cells(_ARTIFACT_FIELD, artifact, key, source)
            run_id, step = int(artifact[MetricColumn.RUN_ID]), int(artifact[MetricColumn.STEP])
            rows.append(
                {
                    **values,
                    **_run_cells(run_id, source.names),
                    MetricColumn.STEP: step,
                    "key": key,
                    **found.cells,
                    _ROW_ID_FIELD: f"{run_id}/{step}/{key}",
                }
            )
            tag_titles |= found.tag_titles
            thumbnails |= found.thumbnail
    if not rows:
        return _message_table("No artifacts logged under these keys yet.", parameters, source.context)

    rows.sort(key=lambda row: (row[MetricColumn.RUN_ID], row[MetricColumn.STEP], row["key"]))
    column_defs = [
        _run_column(),
        column_def(MetricColumn.STEP, NUMERIC, headerName="Step", maxWidth=110),
        *([column_def("key", TEXT, headerName="Key")] if len(columns.artifacts) > 1 else []),
        *_artifact_columns(_ARTIFACT_FIELD, "Artifact", tag_titles, rows),
        *_column_group(
            "Hyperparameters",
            [
                column_def(c, infer_column_dtype(rows, c), headerName=c.removeprefix(HPARAM_COLUMN_PREFIX))
                for c in columns.hparams
            ],
        ),
        *_column_group("Metrics", [column_def(c, infer_column_dtype(rows, c)) for c in columns.metrics]),
    ]
    return _table(
        column_defs,
        rows,
        parameters=parameters,
        context=source.context,
        layers=source.layer_defaults() if thumbnails else None,
    )


def _empty_message(parameters: TableChartSettings, dataframe: pd.DataFrame) -> str | None:
    """What a table says instead of its rows, or `None` when it has rows to show."""
    # A new table reads nothing until something is picked, and says so where its values would be (#393).
    if parameters.rows is TableRows.RUN and not (
        parameters.show_metrics or parameters.show_hparams or parameters.show_artifacts
    ):
        return _PICK_A_COLUMN
    if dataframe.empty:
        return "No data logged yet."
    return None


class TableChart(ChartType[TableChartSettings, pd.DataFrame, html.Div], frozen=True, extra="forbid"):
    """A data table over metrics, hyperparameters and artifacts."""

    name: typing.ClassVar[str] = "table"

    @classmethod
    @typing.override
    def parameter_type(cls) -> type[TableChartSettings]:
        return TableChartSettings

    @classmethod
    @typing.override
    def render(cls, parameters: TableChartSettings, dataframe: pd.DataFrame) -> html.Div:
        return cls.render_in(parameters, dataframe, DEFAULT_RENDER_CONTEXT)

    @classmethod
    @typing.override
    def render_in(
        cls, parameters: TableChartSettings, dataframe: pd.DataFrame, context: RenderContext
    ) -> html.Div:
        message = _empty_message(parameters, dataframe)
        if message is not None:
            return _message_table(message, parameters, context)
        ordered = (
            dataframe.sort_values([MetricColumn.RUN_ID, MetricColumn.STEP])
            if MetricColumn.STEP in dataframe.columns
            else dataframe
        )
        if parameters.rows is TableRows.FIELD:
            if parameters.row_field not in dataframe.columns:
                return _message_table(f"No {parameters.row_field!r} logged yet.", parameters, context)
            # What a run logged between two values of the row field (an artifact mid-epoch) belongs to the earlier.
            ordered = ordered.assign(
                **{parameters.row_field: ordered.groupby(MetricColumn.RUN_ID)[parameters.row_field].ffill()}
            )
            # Counted before a row is built: past the limit, building and sending them is the cost (#364).
            by = (
                [parameters.row_field]
                if parameters.spread_by_run
                else [MetricColumn.RUN_ID, parameters.row_field]
            )
            limit = TableLimitSettings().max_table_rows
            if (rows := ordered.groupby(by).ngroups) > limit:
                return _message_table(
                    f"A row for each {parameters.row_field} would be {rows:,} rows, more than the {limit:,} a table "
                    "shows. Show a row per run, or a coarser field (an epoch) to see its rows.",
                    parameters,
                    context,
                )
        source = _Source(
            parameters, context, ordered, _selected_columns(parameters, dataframe), _run_names(dataframe)
        )
        match parameters.rows:
            case TableRows.RUN:
                return _render_by_group(source)
            case TableRows.FIELD:
                return _render_spread_by_run(source) if parameters.spread_by_run else _render_by_group(source)
            case TableRows.ARTIFACT:
                return _render_artifact_rows(source)

    @classmethod
    @typing.override
    def data_request(cls, parameters: TableChartSettings) -> DataRequest:
        metrics = KeyPatterns(tuple(parameters.show_metrics))
        field = {parameters.row_field} if parameters.rows is TableRows.FIELD else set()
        # Every row has its step. A table that shows no metric at all (only hyperparameters, or artifacts) asks for none,
        # so it never reads every metric of the experiment.
        named = metrics.exact | field | ({MetricColumn.STEP} if metrics.patterns or field else set())
        # A row per run shows one value of each metric, so the series need not be read to the end (or at all).
        # Rows of a field are the steps themselves. `Aggregate` is named as the `MetricReduction` it is (see its test).
        reductions = (
            MetricReductions(default=MetricReduction(parameters.aggregate))
            if parameters.rows is TableRows.RUN
            else MetricReductions()
        )
        artifacts = KeyPatterns(tuple(parameters.show_artifacts))
        # A pattern is fetched by the text before its first wildcard, a superset that the chart then narrows to the pattern.
        # The overlays of a picture shown by its key are drawn over it, so they are fetched with it.
        hparams = KeyPatterns(tuple(parameters.show_hparams))
        return DataRequest(
            metrics=frozenset(named),
            metric_patterns=metrics.wildcards,
            reductions=reductions,
            hparams=hparams.exact,
            hparam_patterns=hparams.wildcards,
            artifacts=artifacts.exact,
            artifact_prefixes=frozenset(
                {literal_prefix(pattern) for pattern in artifacts.wildcards}
                | {overlay_key(key) for key in artifacts.exact}
            ),
        )

    @classmethod
    @typing.override
    def natural_width(cls, parameters: TableChartSettings) -> int:
        return parameters.width or 700

    @classmethod
    @typing.override
    def field_column_kinds(cls) -> dict[str, ColumnKind]:
        return {
            "row_field": ColumnKind.METRIC,
            "show_metrics": ColumnKind.METRIC,
            "show_hparams": ColumnKind.HPARAM,
            "show_artifacts": ColumnKind.ARTIFACT,
        }


def plug(app: dash.Dash) -> None:
    """
    Plugin: registers the chart type, its cells and stylesheet, and its callbacks.

    One puts a redrawn grid back on its page, and the others show a thumbnail clicked in the enlarged view.
    """
    TableChart.register(allow_override=True)
    serve_picture_viewer(app)
    serve_asset(app, AssetKind.STYLESHEET, _CSS_PATH.name, _CSS_PATH.read_bytes())
    serve_asset(app, AssetKind.SCRIPT, _CELLS_PATH.name, _CELLS_PATH.read_bytes())
    app.clientside_callback(
        _PAGE_JS.source,
        Output({"type": _GRID_TYPE, "chart": MATCH}, "paginationGoTo"),
        Input({"type": _GRID_TYPE, "chart": MATCH}, "paginationInfo"),
        State({"type": _GRID_TYPE, "chart": MATCH}, "id"),
    )
    shown = {"type": _SHOWN_TYPE, "instance": MATCH}
    # The enlarged view shows the picture clicked while it is open, and sets the picture's `src` itself, from the browser,
    # once it has loaded; its layers are drawn over it once it is in place.
    app.clientside_callback(
        _VIEW_PICTURE_JS.source,
        Output(VIEWER_IDS.picture(MATCH), "src"),
        Input(VIEWER_IDS.modal(MATCH), "opened"),
        Input(shown, "data"),
        prevent_initial_call=True,
    )
    app.clientside_callback(
        _VIEW_LAYERS_JS.source,
        Output(VIEWER_IDS.layers(MATCH), "style"),
        Input(VIEWER_IDS.picture(MATCH), "src"),
        State(shown, "data"),
        prevent_initial_call=True,
    )
