"""The grid of a run list: the same on every page, so the list reads the same wherever it is."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, Final

from dlboard.models import MetricColumn, RunId
from dlboard.serve import series_swatch_class
from dlboard.serve._grid import Tooltips, grid
from dlboard.serve._pages._run_list import _columns

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    import dash_ag_grid as dag

ROW_HEIGHT: Final = 34
TWO_LINE_ROW_HEIGHT: Final = 46
"""A row of a list of runs of several experiments: the run's name, and under it the experiment it is of."""
MIN_SHOWN_ROWS: Final = 5
"""The fewest rows the table shrinks to under what is above it in the sidebar, if it has that many."""
BORDERS: Final = 3
"""The grid's top and bottom borders and its header's: a pixel short of them and the body scrolls, its scrollbar over the status."""
HEADER_LINE_HEIGHT: Final = 16
"""Each line of a wrapped header (`grid`) past its first, which `ROW_HEIGHT` holds."""
HEADER_CHARACTERS_PER_LINE: Final = 9
"""About how many characters of a column's name a line of its header holds, in a column no wider than `VALUE_MIN_WIDTH`."""
MAX_HEADER_LINES: Final = 3
"""As many lines as a header wraps over (`_shell.css`)."""
SCROLLBAR_ROOM: Final = 10
"""Room under the rows for the sideways scrollbar of columns past what fits (none on a screen whose scrollbars overlay)."""


def grid_rows(rows: list[dict[str, Any]], *, swatches: bool) -> list[dict[str, Any]]:
    """
    `rows` as the grid holds them: each with the id the grid knows its run by, and the color it is drawn in if `swatches`.

    What a grid is drawn with, and what replaces its rows in place (`RowUpdates.replace`), which it matches by that id.
    """
    return [
        {
            **row,
            _columns.ROW_ID_FIELD: str(row[MetricColumn.RUN_ID]),
            **(
                {_columns.SWATCH_FIELD: series_swatch_class(int(row[MetricColumn.RUN_ID]))}
                if swatches
                else {}
            ),
        }
        for row in rows
    ]


def run_grid(  # noqa: PLR0913 -- a run list's columns, rows, selection and swatches, each once
    table_id: str,
    column_defs: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    picked: Collection[RunId],
    *,
    swatches: bool,
    values: Sequence[str] = (),
    **options: Any,  # noqa: ANN401 -- more `dashGridOptions`
) -> dag.AgGrid:
    """
    `rows` (a run each) as a grid of `column_defs` with a checkbox on each row, `picked` already selected.

    A column follows them for each hyperparameter or metric of `values` (`_columns.value_column_def`); past those that fit, the
    grid scrolls sideways.

    Sized to fit its rows (header included, and room for the empty-table overlay), as they come and go
    (`apply_row_updates.js` keeps `--dl-run-rows`), shrunk to the height the sidebar has left under what is above it
    (`_shell.css`), past which it scrolls -- and since it isn't `autoHeight`, ag-grid then only renders
    the rows actually in view, so a 500-run sweep costs the DOM what a 15-run one does. A run drawn in the charts has its
    color there as a dot (`swatches`).
    """
    row_height = TWO_LINE_ROW_HEIGHT if any(_columns.EXPERIMENT_FIELD in row for row in rows) else ROW_HEIGHT
    column_defs = [*column_defs, *(_columns.value_column_def(rows, key) for key in values)]
    # The grid sizes its header to the names it wraps: the table is as tall as its rows under the header it will have, its
    # border and, if it has columns that may not fit, a sideways scrollbar.
    longest = max((len(column.get("headerName") or "") for column in column_defs), default=0)
    lines = min(MAX_HEADER_LINES, max(1, math.ceil(longest / HEADER_CHARACTERS_PER_LINE)))
    frame = ROW_HEIGHT + HEADER_LINE_HEIGHT * (lines - 1) + BORDERS + (SCROLLBAR_ROOM if values else 0)
    shown = "max(var(--dl-run-rows), 2)"
    return grid(
        # Its pins and status say more than their cells show, so its columns keep their own tooltips; the run's name,
        # which a narrow sidebar cuts off, has one too (`run_columns`).
        tooltips=Tooltips.COLUMNS_OWN,
        class_name="dl-run-table",
        style={
            # Less than ag-grid's default padding a side: in a sidebar this narrow it is a third of every column.
            "--ag-cell-horizontal-padding": "8px",
            "--dl-run-rows": str(len(rows)),
            "height": f"calc({frame}px + {row_height}px * {shown})",
            "minHeight": f"calc({frame}px + {row_height}px * min({shown}, {MIN_SHOWN_ROWS}))",
            # Out of the sidebar there is nothing to shrink it, and a table of every row would draw every row.
            "maxHeight": "100dvh",
        },
        id=table_id,
        columnDefs=column_defs,
        rowData=grid_rows(rows, swatches=swatches),
        # A dedicated already-stringified field, not `params.data.run_id` directly -- dash-ag-grid's
        # string-prop JS parser only supports bare expressions (no function calls like `String(...)`),
        # so casting has to happen on the Python side instead.
        getRowId=f"params.data.{_columns.ROW_ID_FIELD}",
        # `getRowId` (and the numeric columns' `valueFormatter`, via `column_def`) are JS expression
        # strings -- dash-ag-grid silently no-ops any string-valued JS prop unless this is set. Safe
        # here: every such string is static and written by us, never derived from user/request data.
        dangerously_allow_code=True,
        selectedRows={
            "ids": [str(row[MetricColumn.RUN_ID]) for row in rows if row[MetricColumn.RUN_ID] in picked]
        },
        columnSize="responsiveSizeToFit",
        dashGridOptions={
            "rowHeight": row_height,
            "headerHeight": ROW_HEIGHT,
            "rowSelection": {
                "mode": "multiRow",
                "checkboxes": True,
                "headerCheckbox": True,
                # With a filter on, the header checkbox is the runs it matches, not every run of a long experiment.
                "selectAll": "filtered",
            },
            "rowClassRules": {"dl-run-focused": f"params.data.{_columns.FOCUSED_FIELD}"},
            # The checkbox column takes no more room than its checkbox, so the run's name can have it.
            "selectionColumnDef": {"width": 32, "minWidth": 32, "maxWidth": 32, "resizable": False},
            "tooltipShowDelay": 300,
            **options,
        },
    )
