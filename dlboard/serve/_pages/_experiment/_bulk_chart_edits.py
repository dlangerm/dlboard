"""
What is done to many charts at once: deleting or selecting those a panel's chart filter matches, and moving those selected.

A panel with many charts is found a few at a time with its chart filter; the same filter says which charts to delete at
once. It is a menu item of the panel, asks first (saying how many charts it reaches), and needs a filter: with none it
would reach every chart of the panel, which deleting the panel says better. It is an edit of the page like any other
(`PageEdit`), so a viewer who does not own the page makes theirs in a copy of it. Changing the settings of the charts a
filter matches is the panel's "Chart settings…" (`_chart_settings_layers.py`).

"Select all charts" needs none: it selects the panel's charts, or those its filter matches, on every page of them. The
charts selected (`_page_selection.py`) are moved here, to a panel picked by name or a new one; deleting them is
`_panel_controls.py`'s, with the deleting of one.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, NamedTuple

import dash_mantine_components as dmc
from dash import Dash, Input, NoUpdate, Output, State, html, no_update
from dash.dcc import Store
from dash.exceptions import PreventUpdate
from pydantic import BaseModel

from dlboard import models
from dlboard.serve._component_ids import ButtonId, DivId, ModalId, StoreId, ValueId
from dlboard.serve._pages._dash_helpers import (
    busy_while_running,
    dialog,
    notice,
    register_open_on_click,
)
from dlboard.serve._pages._experiment import _ids as ids
from dlboard.serve._pages._experiment import _page_edits as edits
from dlboard.serve._pages._experiment import _page_model as page_model
from dlboard.serve._pages._experiment._page_selection import (
    MOVE_CHARTS_STORE_ID,
    SELECT_CHARTS_STORE_ID,
    ChartsRequest,
)
from dlboard.serve._pages._experiment._paging import Paging, chart_matches
from dlboard.serve._pages._experiment._panel_actions import PANEL_COMMAND, PanelCommand, PanelCommandRequest
from dlboard.serve._pages._experiment._views import VIEW_NOTIFY_ID

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

BULK_DELETE_MODAL_ID: ModalId[ids.ExperimentPage] = ModalId("bulk-delete-charts-modal")
BULK_DELETE_TARGET_ID: StoreId[ids.ExperimentPage] = StoreId("bulk-delete-charts-target")
BULK_DELETE_BODY_ID: DivId[ids.ExperimentPage] = DivId("bulk-delete-charts-body")
BULK_DELETE_CONFIRM_ID: ButtonId[ids.ExperimentPage] = ButtonId("bulk-delete-charts-confirm")
BULK_DELETE_CANCEL_ID: ButtonId[ids.ExperimentPage] = ButtonId("bulk-delete-charts-cancel")

MOVE_CHARTS_MODAL_ID: ModalId[ids.ExperimentPage] = ModalId("move-charts-modal")
MOVE_CHARTS_PANEL_ID: ValueId[ids.ExperimentPage] = ValueId("move-charts-panel")
MOVE_CHARTS_ERROR_ID: DivId[ids.ExperimentPage] = DivId("move-charts-error")
MOVE_CHARTS_CONFIRM_ID: ButtonId[ids.ExperimentPage] = ButtonId("move-charts-confirm")
MOVE_CHARTS_CANCEL_ID: ButtonId[ids.ExperimentPage] = ButtonId("move-charts-cancel")


class BulkTarget(BaseModel, frozen=True, extra="forbid"):
    """The charts of one panel that its chart filter matches: what a bulk action asked about reaches."""

    panel: str
    query: str


class _BulkDeleteCtx(edits.EditCtx):
    target: Annotated[BulkTarget | None, State(BULK_DELETE_TARGET_ID, "data")]


class _MoveChartsCtx(edits.EditCtx):
    moving: Annotated[ChartsRequest | None, State(MOVE_CHARTS_STORE_ID, "data")]
    panel: Annotated[str | None, State(MOVE_CHARTS_PANEL_ID, "value")]


def bulk_chart_modals() -> list[Any]:
    """The confirmation of a bulk delete, and where to move charts, for the page to render once, beside the panel area."""
    return [
        dialog(
            BULK_DELETE_MODAL_ID,
            "Delete these charts?",
            Store(id=BULK_DELETE_TARGET_ID),
            dmc.Text(id=BULK_DELETE_BODY_ID),
            action=dmc.Button("Delete", id=BULK_DELETE_CONFIRM_ID, color="red"),
            cancel=BULK_DELETE_CANCEL_ID,
            gap="sm",
        ),
        dialog(
            MOVE_CHARTS_MODAL_ID,
            "",  # says how many, as it opens
            dmc.Autocomplete(
                id=MOVE_CHARTS_PANEL_ID,
                label="Panel",
                description="Pick a panel, or type a new name to make one on this tab",
            ),
            dmc.Text(id=MOVE_CHARTS_ERROR_ID, c="red", size="sm"),
            action=dmc.Button("Move", id=MOVE_CHARTS_CONFIRM_ID),
            cancel=MOVE_CHARTS_CANCEL_ID,
        ),
    ]


def _matching(panels: Sequence[models.PanelInstance[Any, Any]], target: BulkTarget) -> list[Any]:
    """The charts of `target`'s panel its query matches."""
    panel = next((p for p in panels if p.name == target.panel), None)
    return [] if panel is None else [c for c in panel.charts if chart_matches(c, target.query)]


def edit_matching(
    target: BulkTarget,
    change: Callable[[models.ChartInstance[Any, Any]], list[models.ChartInstance[Any, Any]]],
) -> edits.PanelsEdit:
    """An edit of the panels: each chart of `target`'s panel its query matches is replaced by what `change` gives (none, to delete it)."""

    def edit(panels: list[models.PanelInstance[Any, Any]]) -> list[models.PanelInstance[Any, Any]]:
        return [
            p
            if p.name != target.panel
            else p.model_copy(
                update={
                    "charts": [
                        new
                        for chart in p.charts
                        for new in (change(chart) if chart_matches(chart, target.query) else [chart])
                    ]
                }
            )
            for p in panels
        ]

    return edit


def _charts(count: int) -> str:
    return "1 chart" if count == 1 else f"{count} charts"


def _panel_options(panels: list[models.PanelInstance[Any, Any]]) -> list[Any]:
    """Every panel to move charts to, under the tab it is on where there are several."""
    tabs = {
        tab: [p.name for p in held] for tab, held in page_model.group_panels_by_tab(panels).items() if held
    }
    if len(tabs) == 1:
        return [name for names in tabs.values() for name in names]
    return [{"group": tab or page_model.UNGROUPED_TAB_LABEL, "items": names} for tab, names in tabs.items()]


class _OpenedMove(NamedTuple):
    """The move dialog as it opens: each field is an output of `open_move_charts`, in its order."""

    opened: bool
    title: str
    panels: list[Any]
    panel: str
    error: str


def _register_move_charts(app: Dash) -> None:
    @app.callback(
        Output(MOVE_CHARTS_MODAL_ID, "opened", allow_duplicate=True),
        Output(MOVE_CHARTS_MODAL_ID, "title"),
        Output(MOVE_CHARTS_PANEL_ID, "data"),
        Output(MOVE_CHARTS_PANEL_ID, "value"),
        Output(MOVE_CHARTS_ERROR_ID, "children", allow_duplicate=True),
        Input(MOVE_CHARTS_STORE_ID, "data"),
        State(ids.STATE_PAGE_STORAGE, "data"),
        prevent_initial_call=True,
    )
    def open_move_charts(data: dict[str, Any], page_json: str) -> _OpenedMove:
        moving = ChartsRequest.model_validate(data).charts
        panels = page_model.BasicExperimentPage.model_validate_json(page_json).panels
        return _OpenedMove(
            opened=True,
            title=f"Move {_charts(len(moving))}",
            panels=_panel_options(panels),
            panel="",
            error="",
        )

    @app.callback(
        Output(ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(MOVE_CHARTS_MODAL_ID, "opened", allow_duplicate=True),
        Output(MOVE_CHARTS_ERROR_ID, "children"),
        Input(MOVE_CHARTS_CONFIRM_ID, "n_clicks"),
        _MoveChartsCtx.states(),
        prevent_initial_call=True,
        running=busy_while_running(MOVE_CHARTS_CONFIRM_ID),
    )
    def move_to_panel(
        n_clicks: int, states: dict[str, Any]
    ) -> tuple[html.Div | NoUpdate, str | NoUpdate, bool | NoUpdate, str]:
        """Move the charts to the end of the panel named, made on the tab shown if there is none, and show them there."""
        ctx = _MoveChartsCtx.model_validate(states)
        if not n_clicks or ctx.moving is None:
            raise PreventUpdate
        moving, name = ctx.moving.charts, (ctx.panel or "").strip()
        if not name:
            return no_update, no_update, no_update, "Pick a panel, or name a new one"
        held = page_model.BasicExperimentPage.model_validate_json(ctx.page_json).panels
        paging = Paging.model_validate_json(ctx.paging_json)
        tab = next((p.tab for p in held if p.name == name), paging.shown_tab(held))

        def move(panels: list[models.PanelInstance[Any, Any]]) -> list[models.PanelInstance[Any, Any]]:
            if not page_model.panel_name_taken(panels, name):
                panels = [*panels, models.PanelInstance(name=name, tab=tab)]
            return page_model.move_charts(panels, moving, name)

        page, container = edits.commit(
            ctx.page_json,
            ctx.paging_json,
            edits.PageEdit(
                panels=move,
                tab=tab,
                open_panels=[*(p for p in paging.opened(held) if p != name), name],
                reveal=edits.RevealChart(moving[0]),
            ),
        )
        return container, page.model_dump_json(), False, ""

    register_open_on_click(app, MOVE_CHARTS_MODAL_ID, MOVE_CHARTS_CANCEL_ID, opened=False)


def register_bulk_chart_edits(app: Dash) -> None:
    _register_move_charts(app)

    @app.callback(
        Output(SELECT_CHARTS_STORE_ID, "data"),
        Input(PANEL_COMMAND.of(PanelCommand.SELECT_CHARTS), "data"),
        State(ids.STATE_PAGE_STORAGE, "data"),
        State(ids.PANEL_PAGING_ID, "data"),
        prevent_initial_call=True,
    )
    def select_charts(data: dict[str, Any], page_json: str, paging_json: str) -> dict[str, Any]:
        """Every chart of a panel that its chart filter matches, for the browser to select: only the server matches a filter."""
        panel = PanelCommandRequest.model_validate(data).panel
        target = BulkTarget(panel=panel, query=Paging.model_validate_json(paging_json).chart_paging(panel).q)
        matching = _matching(page_model.BasicExperimentPage.model_validate_json(page_json).panels, target)
        if not matching:
            raise PreventUpdate
        return ChartsRequest(charts=[chart.id for chart in matching]).model_dump()

    @app.callback(
        Output(BULK_DELETE_MODAL_ID, "opened", allow_duplicate=True),
        Output(BULK_DELETE_TARGET_ID, "data"),
        Output(BULK_DELETE_BODY_ID, "children"),
        Output(VIEW_NOTIFY_ID, "sendNotifications", allow_duplicate=True),
        Input(PANEL_COMMAND.of(PanelCommand.BULK_DELETE), "data"),
        State(ids.STATE_PAGE_STORAGE, "data"),
        State(ids.PANEL_PAGING_ID, "data"),
        prevent_initial_call=True,
    )
    def open_bulk_delete(
        data: dict[str, Any], page_json: str, paging_json: str
    ) -> tuple[bool | NoUpdate, Any, Any, Any]:
        panel = PanelCommandRequest.model_validate(data).panel
        target = BulkTarget(panel=panel, query=Paging.model_validate_json(paging_json).chart_paging(panel).q)
        matching = _matching(page_model.BasicExperimentPage.model_validate_json(page_json).panels, target)
        if not target.query.strip():
            return (
                False,
                no_update,
                no_update,
                notice(
                    "No charts to change", "Type in the panel's chart filter first: it says which charts."
                ),
            )
        if not matching:
            return (
                False,
                no_update,
                no_update,
                notice("No charts to change", f"No chart of {target.panel} matches {target.query!r}."),
            )
        body = (
            f"This deletes the {_charts(len(matching))} of {target.panel} that match {target.query!r}. "
            "This can't be undone."
        )
        return True, target.model_dump(), body, no_update

    @app.callback(
        Output(ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(BULK_DELETE_MODAL_ID, "opened", allow_duplicate=True),
        Input(BULK_DELETE_CONFIRM_ID, "n_clicks"),
        _BulkDeleteCtx.states(),
        prevent_initial_call=True,
        running=busy_while_running(BULK_DELETE_CONFIRM_ID),
    )
    def bulk_delete(
        n_clicks: int, states: dict[str, Any]
    ) -> tuple[html.Div | NoUpdate, str | NoUpdate, bool]:
        ctx = _BulkDeleteCtx.model_validate(states)
        target = ctx.target
        if not n_clicks or target is None:
            raise PreventUpdate

        page, container = edits.commit(
            ctx.page_json, ctx.paging_json, edits.PageEdit(panels=edit_matching(target, lambda _chart: []))
        )
        return container, page.model_dump_json(), False

    register_open_on_click(app, BULK_DELETE_MODAL_ID, BULK_DELETE_CANCEL_ID, opened=False)
