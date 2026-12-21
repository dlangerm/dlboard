"""The columns and fields every run list has: an eye, the run's name as a link, how it ended, and a menu of what to do to it."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final, NamedTuple

from dlboard import models
from dlboard.models import RUN_NAME_COLUMN, MetricColumn
from dlboard.serve import _grid
from dlboard.serve._format import format_duration
from dlboard.serve._pages._dataframe_helpers import run_display_name
from dlboard.serve._pages._run_list._ids import request_store_id

if TYPE_CHECKING:
    from collections.abc import Sequence

    from dlboard.models import Run
    from dlboard.serve._pages._run_list._ids import RunListSurface
    from dlboard.serve._pages._run_list._model import RunAction

ROW_ID_FIELD: Final = "_row_id"
SWATCH_FIELD: Final = "_swatch"
DRAWN_FIELD: Final = "_drawn"
HREF_FIELD: Final = "_href"
EXPERIMENT_FIELD: Final = "_experiment"
FOCUSED_FIELD: Final = "_focused"
STATUS_FIELD: Final = "_status"
DURATION_FIELD: Final = "_duration_s"
STATUS_MARK_FIELD: Final = "_status_mark"
STATUS_DETAIL_FIELD: Final = "_status_detail"
"""Reserved row fields (underscore-prefixed, like `_swatch`): a hyperparameter or metric named "status" can't shadow them."""
KEPT_FIELD: Final = "_kept"
"""Whether the run is kept: retention never deletes it. Drawn as a lock after its name (`DlboardRunLink`)."""
TAGS_FIELD: Final = "_tags"
"""The run's tags, by name: drawn after its name (`DlboardRunLink`), and matched by the Run column's filter."""

EYE_COLUMN_WIDTH: Final = 32
NAME_MIN_WIDTH: Final = 160
"""The name is what the list is for: past this the columns scroll sideways rather than cut it shorter."""
VALUE_MIN_WIDTH: Final = 80
"""A hyperparameter's or metric's column: past this the columns scroll sideways rather than squeeze it further."""
STATUS_WIDTH: Final = 32
ROW_MENU_WIDTH: Final = 32
"""A mark of how the run ended (`_status_look`), which leaves the name the room "✕ 1h 2m" took; its hint says how long."""


class _StatusLook(NamedTuple):
    """How a run that ended one way is marked in the list."""

    mark: str
    color: str


def _status_look(status: models.RunStatus) -> _StatusLook:
    """How a run that ended as `status` is marked in the list, and the mark's color."""
    match status:
        case models.RunStatus.RUNNING:
            return _StatusLook("●", "var(--mantine-color-blue-5)")
        case models.RunStatus.FINISHED:
            return _StatusLook("✓", "var(--mantine-color-dimmed)")
        case models.RunStatus.FAILED:
            return _StatusLook("✕", "var(--mantine-color-red-6)")
        case models.RunStatus.UNKNOWN:
            return _StatusLook("?", "var(--mantine-color-yellow-6)")


def _duration_seconds(run: Run) -> int | None:
    """How long the run took, if it has ended."""
    return int((run.ended_at - run.created_at).total_seconds()) if run.ended_at else None


def _status_detail(run: Run) -> str:
    """The cell's tooltip: how the run ended and how long it took, in words. Empty for a run with no status."""
    seconds = _duration_seconds(run)
    after = "" if seconds is None else f" after {format_duration(seconds)}"
    match run.status:
        case None:
            return ""
        case models.RunStatus.RUNNING:
            return "running"
        case models.RunStatus.FINISHED | models.RunStatus.FAILED:
            return f"{run.status.value}{after}"
        case models.RunStatus.UNKNOWN if run.lost_at is not None:
            return f"lost: it stopped being heard from{after}, so its process likely died"
        case models.RunStatus.UNKNOWN:
            return f"ended without saying how{after}"


def run_fields(run: Run, tags: Sequence[str] = ()) -> dict[str, Any]:
    """The fields of a run's row that every run list has: its id and name, how it ended and how long it took, its tags."""
    return {
        MetricColumn.RUN_ID: run.id,
        RUN_NAME_COLUMN: run_display_name(run),
        STATUS_FIELD: run.status.value if run.status else None,
        DURATION_FIELD: _duration_seconds(run),
        STATUS_MARK_FIELD: _status_look(run.status).mark if run.status else "",
        STATUS_DETAIL_FIELD: _status_detail(run),
        KEPT_FIELD: run.kept_at is not None,
        TAGS_FIELD: list(tags),
    }


def eye_column_def(surface: RunListSurface) -> dict[str, Any]:
    """
    Whether the run is drawn in the charts, as an eye to click.

    Its header is an eye too (`EYE_HEADER`), which draws or hides every run the list's filters let through, written to the
    request store of `surface`'s list as its other actions are.
    """
    return {
        "field": DRAWN_FIELD,
        "headerName": "",
        "headerComponent": _grid.EYE_HEADER,
        "headerComponentParams": {"store": request_store_id(surface)},
        "cellRenderer": _grid.EYE_RENDERER,
        "cellClass": "dl-eye-cell",
        "headerClass": "dl-eye-header-cell",
        "sortable": False,
        "filter": False,
        "width": EYE_COLUMN_WIDTH,
        "maxWidth": EYE_COLUMN_WIDTH,
        "suppressSizeToFit": True,
    }


def row_menu_column_def(*offered: RunAction) -> dict[str, Any]:
    """
    A ⋯ at the end of each row, shown as the row is hovered, which opens a menu of the `offered` actions on that run alone.

    Pinned to the list's right edge, so it stays in reach however many columns scroll past. A choice is written to the list's
    request store as an eye's is, without selecting the run: what was selected stays so.
    """
    return {
        "colId": "_menu",
        "headerName": "",
        "sortable": False,
        "filter": False,
        "pinned": "right",
        "lockPinned": True,
        "suppressMovable": True,
        "cellRenderer": _grid.ROW_MENU_RENDERER,
        "cellRendererParams": {"offered": [action.value for action in offered]},
        "cellClass": "dl-row-menu-cell",
        "width": ROW_MENU_WIDTH,
        "maxWidth": ROW_MENU_WIDTH,
        "suppressSizeToFit": True,
    }


def name_column_def(*, swatch: bool) -> dict[str, Any]:
    """
    The run's name, as a link to the run (its row's `_href`); with its color in the charts as a dot, if it is drawn there.

    Its tags follow it, and its filter matches them and how the run ended as well as the name: `baseline` keeps the runs
    tagged that, `failed` the runs that failed.
    """
    return {
        "field": RUN_NAME_COLUMN,
        "headerName": "Run",
        "headerTooltip": "The run, and its tags: the filter matches either, or how the run ended",
        "sortable": True,
        "filter": True,
        # dash-ag-grid reads a function as an expression of its own, not JavaScript: no spread, so the rest is joined on.
        "filterValueGetter": {
            "function": f"params.data.{RUN_NAME_COLUMN} + ' ' + (params.data.{TAGS_FIELD} || []).join(' ')"
            f" + ' ' + (params.data.{STATUS_FIELD} || '')"
        },
        "cellRenderer": _grid.RUN_LINK_RENDERER,
        # A sidebar this narrow cuts a long name off: its whole name is its tooltip.
        "tooltipField": RUN_NAME_COLUMN,
        "minWidth": NAME_MIN_WIDTH,
        # Each run's chart color as a dot before its name, so the list doubles as the legend.
        **({"cellClass": {"function": f"params.data.{SWATCH_FIELD}"}} if swatch else {}),
    }


def status_column_def() -> dict[str, Any]:
    """How the run ended, as a mark, and how long it took in its hint. Sorts by how long; the Run column filters by it."""
    return {
        "field": DURATION_FIELD,
        "headerName": "",
        "headerTooltip": "How the run ended, and how long it took: sorts by how long",
        "sortable": True,
        "filter": False,
        "valueFormatter": {"function": f"params.data.{STATUS_MARK_FIELD}"},
        "tooltipField": STATUS_DETAIL_FIELD,
        "cellClass": "dl-status-cell",
        "width": STATUS_WIDTH,
        "minWidth": STATUS_WIDTH,
        "maxWidth": STATUS_WIDTH,
        "suppressSizeToFit": True,
        "cellStyle": {
            "styleConditions": [
                {
                    "condition": f"params.data.{STATUS_FIELD} == '{status.value}'",
                    "style": {"color": _status_look(status).color},
                }
                for status in models.RunStatus
            ]
        },
    }


def value_column_def(rows: list[dict[str, Any]], key: str) -> dict[str, Any]:
    """A hyperparameter's or metric's column, typed by the values `rows` hold, no narrower than `VALUE_MIN_WIDTH`."""
    return _grid.column_def(key, _grid.infer_column_dtype(rows, key), minWidth=VALUE_MIN_WIDTH)
