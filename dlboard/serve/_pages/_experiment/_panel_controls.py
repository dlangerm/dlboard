"""
Panel/chart CRUD: create/rename/delete/move a panel; delete/move a chart; toggle a panel's sync/layout.

Owns its ids, the rename-panel and delete-panel/chart confirm modals (rendered once by the experiment
page, beside the panel area -- see `panel_control_modals`), and the callbacks behind them. Adding or
editing a chart is `_chart_editor.py`'s; tabs are `_tab_controls.py`'s.

An edit's callback reads its `State`s as one `edits.EditCtx` (see `CallbackStates`).

Each feature (create, delete-chart, delete-panel, move, toggle, rename) registers via its own small
`_register_*` function -- mirroring `simple_admin_page.py`'s existing
`_register_tab_callbacks`/`_register_restore_callback`/`_register_purge_callbacks` split -- so no
single function accumulates enough nested callbacks to trip ruff's complexity/statement limits.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

import dash_mantine_components as dmc
from dash import Dash, Input, NoUpdate, Output, State, ctx, html, no_update
from dash.dcc import Store
from dash.exceptions import PreventUpdate
from pydantic import BaseModel, Field

from dlboard.models import PanelInstance
from dlboard.serve._component_ids import ButtonId, DivId, ModalId, StoreId, ValueId
from dlboard.serve._pages._dash_helpers import busy_while_running, require_triggered_id
from dlboard.serve._pages._experiment import _chart_view as chart_view
from dlboard.serve._pages._experiment import _ids as ids
from dlboard.serve._pages._experiment import _page_edits as edits
from dlboard.serve._pages._experiment import _page_model as page_model
from dlboard.serve._pages._experiment import _panel_actions
from dlboard.serve._pages._experiment import _panel_view as panel_view
from dlboard.serve._pages._experiment._bulk_chart_edits import bulk_chart_modals, register_bulk_chart_edits
from dlboard.serve._pages._experiment._chart_settings_layers import (
    chart_settings_modal,
    register_chart_settings,
)
from dlboard.serve._pages._experiment._paging import Paging
from dlboard.serve._pages._experiment._panel_selection import DELETE_PANELS_STORE_ID, PanelsRequest

if TYPE_CHECKING:
    from dash.development.base_component import Component


# --- rename-panel modal ---
RENAME_PANEL_MODAL_ID: ModalId[ids.ExperimentPage] = ModalId("rename-panel-modal")
RENAME_PANEL_TARGET_ID: StoreId[ids.ExperimentPage] = StoreId("rename-panel-target")
RENAME_PANEL_NAME_INPUT_ID: ValueId[ids.ExperimentPage] = ValueId("rename-panel-name-input")
RENAME_PANEL_ERROR_ID: DivId[ids.ExperimentPage] = DivId("rename-panel-error")
RENAME_PANEL_SAVE_ID: ButtonId[ids.ExperimentPage] = ButtonId("rename-panel-save")
RENAME_PANEL_CANCEL_ID: ButtonId[ids.ExperimentPage] = ButtonId("rename-panel-cancel")

# --- delete-panel / delete-chart confirm modals ---
DELETE_PANEL_MODAL_ID: ModalId[ids.ExperimentPage] = ModalId("delete-panel-modal")
DELETE_PANEL_TARGET_ID: StoreId[ids.ExperimentPage] = StoreId("delete-panel-target")
DELETE_PANEL_QUESTION_ID: DivId[ids.ExperimentPage] = DivId("delete-panel-question")
DELETE_PANEL_CONFIRM_ID: ButtonId[ids.ExperimentPage] = ButtonId("delete-panel-confirm")
DELETE_PANEL_CANCEL_ID: ButtonId[ids.ExperimentPage] = ButtonId("delete-panel-cancel")

DELETE_CHART_MODAL_ID: ModalId[ids.ExperimentPage] = ModalId("delete-chart-modal")
DELETE_CHART_TARGET_ID: StoreId[ids.ExperimentPage] = StoreId("delete-chart-target")
DELETE_CHART_CONFIRM_ID: ButtonId[ids.ExperimentPage] = ButtonId("delete-chart-confirm")
DELETE_CHART_CANCEL_ID: ButtonId[ids.ExperimentPage] = ButtonId("delete-chart-cancel")

# --- drag-and-drop reorder requests: a completed drag reports here (`_experiment_page_dragdrop.js`
# calls `set_props` on drop). Live in the static page layout (`serve/_pages/experiment.py`), not the
# panel area's render tree, so the drop target always exists regardless of what's rendered underneath it. ---
PANEL_REORDER_STORE_ID: StoreId[ids.ExperimentPage] = StoreId("panel-reorder-request")
CHART_REORDER_STORE_ID: StoreId[ids.ExperimentPage] = StoreId("chart-reorder-request")
CHART_PANEL_MOVE_STORE_ID: StoreId[ids.ExperimentPage] = StoreId("chart-panel-move-request")


class PanelReorderRequest(BaseModel, frozen=True, extra="forbid"):
    """A completed drag of panels: move `panels`, the dragged one first, to just before/after `target`."""

    panels: list[str] = Field(min_length=1)
    target: str
    after: bool


class ChartReorderRequest(BaseModel, frozen=True, extra="forbid"):
    """A completed chart drag: move the chart at `index` in `panel` to just before/after `target_index`."""

    panel: str
    index: int
    target_index: int
    after: bool


class ChartPanelMoveRequest(BaseModel, frozen=True, extra="forbid"):
    """
    A chart dropped into a *different* panel: move the chart at `index` in `panel` to `target_panel`.

    `target_index` is `None` when the drop landed on the target panel's body generally (an empty
    panel, or anywhere that isn't one of its existing charts) rather than on one of its charts --
    the chart is appended there instead of inserted at a particular position.
    """

    panel: str
    index: int
    target_panel: str
    target_index: int | None
    after: bool


class _DeleteChartCtx(edits.EditCtx):
    target: Annotated[chart_view.ChartTargetData | None, State(DELETE_CHART_TARGET_ID, "data")]


class _DeletePanelCtx(edits.EditCtx):
    targets: Annotated[list[str] | None, State(DELETE_PANEL_TARGET_ID, "data")]


class _RenamePanelCtx(edits.EditCtx):
    old_name: Annotated[str | None, State(RENAME_PANEL_TARGET_ID, "data")]
    new_name: Annotated[str | None, State(RENAME_PANEL_NAME_INPUT_ID, "value")]


def _rename_panel_modal() -> dmc.Modal:
    return dmc.Modal(
        id=RENAME_PANEL_MODAL_ID,
        title="Rename panel",
        opened=False,
        children=[
            Store(id=RENAME_PANEL_TARGET_ID),
            dmc.Stack(
                [
                    dmc.TextInput(id=RENAME_PANEL_NAME_INPUT_ID, label="Panel name"),
                    dmc.Text(id=RENAME_PANEL_ERROR_ID, c="red", size="sm"),
                    dmc.Group(
                        [
                            dmc.Button("Cancel", id=RENAME_PANEL_CANCEL_ID, variant="default"),
                            dmc.Button("Save", id=RENAME_PANEL_SAVE_ID),
                        ],
                        justify="flex-end",
                    ),
                ],
            ),
        ],
    )


def _delete_confirm_modal(  # noqa: PLR0913
    *,
    modal_id: ModalId[ids.ExperimentPage],
    target_id: StoreId[ids.ExperimentPage],
    confirm_id: ButtonId[ids.ExperimentPage],
    cancel_id: ButtonId[ids.ExperimentPage],
    title: str,
    body: dmc.Text,
) -> dmc.Modal:
    return dmc.Modal(
        id=modal_id,
        title=title,
        opened=False,
        children=[
            Store(id=target_id),
            body,
            dmc.Group(
                [
                    dmc.Button("Cancel", id=cancel_id, variant="default"),
                    dmc.Button("Delete", id=confirm_id, color="red"),
                ],
                justify="flex-end",
                mt="sm",
            ),
        ],
    )


def panel_control_modals() -> list[Component]:
    """The rename-panel, delete and bulk-edit modals, for the experiment page to render once, beside the panel area."""
    return [
        _rename_panel_modal(),
        _delete_confirm_modal(
            modal_id=DELETE_PANEL_MODAL_ID,
            target_id=DELETE_PANEL_TARGET_ID,
            confirm_id=DELETE_PANEL_CONFIRM_ID,
            cancel_id=DELETE_PANEL_CANCEL_ID,
            title="",  # says which with the question, as it opens
            body=dmc.Text(id=DELETE_PANEL_QUESTION_ID),
        ),
        _delete_confirm_modal(
            modal_id=DELETE_CHART_MODAL_ID,
            target_id=DELETE_CHART_TARGET_ID,
            confirm_id=DELETE_CHART_CONFIRM_ID,
            cancel_id=DELETE_CHART_CANCEL_ID,
            title="Delete this chart?",
            body=dmc.Text("This can't be undone."),
        ),
        *bulk_chart_modals(),
        chart_settings_modal(),
    ]


def _register_create_panel(app: Dash) -> None:
    @app.callback(
        Output(ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(panel_view.NEW_PANEL_NAME_ID, "error"),
        Input(panel_view.NEW_PANEL_ID, "n_clicks"),
        Input(panel_view.NEW_PANEL_NAME_ID, "n_submit"),
        State(panel_view.NEW_PANEL_NAME_ID, "value"),
        State(ids.STATE_PAGE_STORAGE, "data"),
        State(ids.PANEL_PAGING_ID, "data"),
        prevent_initial_call=True,
        running=busy_while_running(panel_view.NEW_PANEL_ID),
    )
    def create_panel(
        n_clicks: int | None, n_submit: int | None, panel_name: str | None, page_json: str, paging_json: str
    ) -> tuple[Any, str | NoUpdate, str | None]:
        """Add an empty panel to whichever tab is showing, so it appears right where you are."""
        if not n_clicks and not n_submit:
            raise PreventUpdate
        panel_name = (panel_name or "").strip()
        curr_page = page_model.BasicExperimentPage.model_validate_json(page_json)
        if not panel_name:
            return no_update, no_update, "Give the panel a name"
        if page_model.panel_name_taken(curr_page.panels, panel_name):
            return no_update, no_update, f"A panel named {panel_name!r} already exists"

        tab = Paging.model_validate_json(paging_json).shown_tab(curr_page.panels)
        page, container = edits.commit(
            page_json,
            paging_json,
            edits.PageEdit(
                panels=lambda panels: [*panels, PanelInstance(name=panel_name, tab=tab)],
                reveal=edits.RevealPanel(panel_name),
            ),
        )
        return container, page.model_dump_json(), None


def _register_delete_chart(app: Dash) -> None:
    # --- delete chart: click opens a confirm modal, Delete in the modal does the actual mutation ---
    @app.callback(
        Output(DELETE_CHART_MODAL_ID, "opened", allow_duplicate=True),
        Output(DELETE_CHART_TARGET_ID, "data"),
        Input(chart_view.DELETE_CHART_BUTTON.all(), "n_clicks"),
        prevent_initial_call=True,
    )
    def open_delete_chart_modal(_n_clicks_list: list[int]) -> tuple[bool, dict[str, Any]]:
        triggered = require_triggered_id(chart_view.ChartID)
        return True, chart_view.ChartTargetData(panel=triggered.panel, index=triggered.index).model_dump()

    @app.callback(
        Output(ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(DELETE_CHART_MODAL_ID, "opened", allow_duplicate=True),
        Input(DELETE_CHART_CONFIRM_ID, "n_clicks"),
        _DeleteChartCtx.states(),
        prevent_initial_call=True,
        running=busy_while_running(DELETE_CHART_CONFIRM_ID),
    )
    def delete_chart(
        n_clicks: int, states: dict[str, Any]
    ) -> tuple[html.Div | NoUpdate, str | NoUpdate, bool]:
        delete_ctx = _DeleteChartCtx.model_validate(states)
        target = delete_ctx.target
        if not n_clicks or not target:
            raise PreventUpdate
        panel_name, index = target.panel, target.index

        def remove_chart(panels: list[Any]) -> list[Any]:
            return [
                p
                if p.name != panel_name
                else p.model_copy(update={"charts": [c for i, c in enumerate(p.charts) if i != index]})
                for p in panels
            ]

        page, container = edits.commit(
            delete_ctx.page_json, delete_ctx.paging_json, edits.PageEdit(panels=remove_chart)
        )
        return container, page.model_dump_json(), False

    @app.callback(
        Output(DELETE_CHART_MODAL_ID, "opened", allow_duplicate=True),
        Input(DELETE_CHART_CANCEL_ID, "n_clicks"),
        prevent_initial_call=True,
    )
    def cancel_delete_chart(n_clicks: int) -> bool:
        if not n_clicks:
            raise PreventUpdate
        return False


def _delete_question(panels: list[PanelInstance[Any, Any]]) -> tuple[str, str]:
    """What the confirm modal asks before deleting `panels`: its title, and what goes with them, named as some may be off screen."""
    if len(panels) == 1:
        return "Delete this panel?", "This deletes the panel and every chart in it. This can't be undone."
    charts = sum(len(p.charts) for p in panels)
    names = ", ".join(p.name for p in panels)
    return (
        f"Delete {len(panels)} panels?",
        f"This deletes {names}, and the {charts} chart{'' if charts == 1 else 's'} in them. This can't be undone.",
    )


def _register_delete_panel(app: Dash) -> None:
    # --- delete panels: same shape as delete chart, above, for one from its menu or the selected ones ---
    @app.callback(
        Output(DELETE_PANEL_MODAL_ID, "opened", allow_duplicate=True),
        Output(DELETE_PANEL_MODAL_ID, "title"),
        Output(DELETE_PANEL_QUESTION_ID, "children"),
        Output(DELETE_PANEL_TARGET_ID, "data"),
        Input(_panel_actions.PANEL_COMMAND.of(_panel_actions.PanelCommand.DELETE), "data"),
        Input(DELETE_PANELS_STORE_ID, "data"),
        State(ids.STATE_PAGE_STORAGE, "data"),
        prevent_initial_call=True,
    )
    def open_delete_panel_modal(
        command: dict[str, Any] | None, selection: dict[str, Any] | None, page_json: str
    ) -> tuple[bool, str, str, list[str]]:
        names = (
            PanelsRequest.model_validate(selection).panels
            if ctx.triggered_id == DELETE_PANELS_STORE_ID
            else [_panel_actions.PanelCommandRequest.model_validate(command).panel]
        )
        page = page_model.BasicExperimentPage.model_validate_json(page_json)
        return True, *_delete_question([p for p in page.panels if p.name in names]), names

    @app.callback(
        Output(ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(DELETE_PANEL_MODAL_ID, "opened", allow_duplicate=True),
        Input(DELETE_PANEL_CONFIRM_ID, "n_clicks"),
        _DeletePanelCtx.states(),
        prevent_initial_call=True,
        running=busy_while_running(DELETE_PANEL_CONFIRM_ID),
    )
    def delete_panels(
        n_clicks: int, states: dict[str, Any]
    ) -> tuple[html.Div | NoUpdate, str | NoUpdate, bool]:
        delete_ctx = _DeletePanelCtx.model_validate(states)
        names = delete_ctx.targets
        if not n_clicks or not names:
            raise PreventUpdate
        deleted = set(names)

        def remove(panels: list[PanelInstance[Any, Any]]) -> list[PanelInstance[Any, Any]]:
            return [p for p in panels if p.name not in deleted]

        page, container = edits.commit(
            delete_ctx.page_json, delete_ctx.paging_json, edits.PageEdit(panels=remove)
        )
        return container, page.model_dump_json(), False

    @app.callback(
        Output(DELETE_PANEL_MODAL_ID, "opened", allow_duplicate=True),
        Input(DELETE_PANEL_CANCEL_ID, "n_clicks"),
        prevent_initial_call=True,
    )
    def cancel_delete_panel(n_clicks: int) -> bool:
        if not n_clicks:
            raise PreventUpdate
        return False


def _register_reorder(app: Dash) -> None:
    """
    Panel/chart drag-and-drop drop handlers -- see `_experiment_page_dragdrop.js`.

    A reorder rebuilds the panel area: only one page of panels, and of each panel's charts, is ever
    rendered, so the new order can't be spliced into the client's tree the way it once could -- what it
    moves between may not be in it. That rebuild fetches only the pages being shown.
    """

    @app.callback(
        Output(ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Input(PANEL_REORDER_STORE_ID, "data"),
        State(ids.STATE_PAGE_STORAGE, "data"),
        State(ids.PANEL_PAGING_ID, "data"),
        prevent_initial_call=True,
    )
    def reorder_panels(data: dict[str, Any] | None, page_json: str, paging_json: str) -> tuple[html.Div, str]:
        if not data:
            raise PreventUpdate
        request = PanelReorderRequest.model_validate(data)
        page, container = edits.commit(
            page_json,
            paging_json,
            edits.PageEdit(
                panels=lambda panels: page_model.reorder_panels(
                    panels, request.panels, request.target, after=request.after
                ),
                reveal=edits.RevealPanel(request.panels[0]),
            ),
        )
        return container, page.model_dump_json()

    @app.callback(
        Output(ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Input(CHART_REORDER_STORE_ID, "data"),
        State(ids.STATE_PAGE_STORAGE, "data"),
        State(ids.PANEL_PAGING_ID, "data"),
        prevent_initial_call=True,
    )
    def reorder_chart(data: dict[str, Any] | None, page_json: str, paging_json: str) -> tuple[html.Div, str]:
        if not data:
            raise PreventUpdate
        request = ChartReorderRequest.model_validate(data)
        panel_name, index = request.panel, request.index
        page, container = edits.commit(
            page_json,
            paging_json,
            edits.PageEdit(
                panels=lambda panels: page_model.reorder_chart(
                    panels, panel_name, index, request.target_index, after=request.after
                ),
                reveal=edits.RevealChartAt(panel_name, index),
            ),
        )
        return container, page.model_dump_json()


def _register_panel_settings(app: Dash) -> None:
    @app.callback(
        Output(ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Input(_panel_actions.PANEL_EDIT_STORE_ID, "data"),
        State(ids.STATE_PAGE_STORAGE, "data"),
        State(ids.PANEL_PAGING_ID, "data"),
        prevent_initial_call=True,
    )
    def edit_panel_settings(
        data: dict[str, Any], page_json: str, paging_json: str
    ) -> tuple[html.Div | NoUpdate, str]:
        """
        Give a panel the settings its actions menu changed (`panel_actions.js`).

        Sync and layout change how every chart in it is drawn, so the page is drawn again; a grid's column count is only
        CSS, which the browser has applied already, so it is saved and no more: drawing every chart of a big panel again
        blanked the page for as long as that took, on every click of the counter.
        """
        request = _panel_actions.PanelActions.model_validate(data)
        panel = next(
            (
                p
                for p in page_model.BasicExperimentPage.model_validate_json(page_json).panels
                if p.name == request.panel
            ),
            None,
        )
        if panel is None:
            raise PreventUpdate
        shown = _panel_actions.PanelSettings.of(panel)
        page_edit = edits.PageEdit(
            panels=lambda panels: page_model.update_panel(
                panels, request.panel, request.settings.model_dump()
            )
        )
        if request.settings.model_copy(update={"grid_columns": shown.grid_columns}) == shown:
            return no_update, edits.save_edit(page_json, page_edit).model_dump_json()
        page, container = edits.commit(page_json, paging_json, page_edit)
        return container, page.model_dump_json()


def _register_chart_panel_move(app: Dash) -> None:
    """
    Move a single chart into a *different* panel by dragging it there.

    See `reorder_chart` for the same-panel case (a cheap client-side splice, since nothing about
    what's fetched/shown changes), which this defers to via `page_model.move_chart_to_panel` if the drop
    somehow targets its own panel.
    """

    @app.callback(
        Output(ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Input(CHART_PANEL_MOVE_STORE_ID, "data"),
        State(ids.STATE_PAGE_STORAGE, "data"),
        State(ids.PANEL_PAGING_ID, "data"),
        prevent_initial_call=True,
    )
    def drop_chart_on_panel(
        data: dict[str, Any] | None,
        page_json: str,
        paging_json: str,
    ) -> tuple[html.Div, str]:
        if not data:
            raise PreventUpdate
        request = ChartPanelMoveRequest.model_validate(data)
        panel_name, index = request.panel, request.index
        target_panel, target_index, after = request.target_panel, request.target_index, request.after

        def move(panels: list[Any]) -> list[Any]:
            return page_model.move_chart_to_panel(
                panels, panel_name, index, target_panel, target_index, after=after
            )

        page, container = edits.commit(
            page_json, paging_json, edits.PageEdit(panels=move, reveal=edits.RevealChartAt(panel_name, index))
        )
        return container, page.model_dump_json()


def _panels_with_renamed_panel(
    panels: list[PanelInstance[Any, Any]], *, old_name: str, new_name: str
) -> list[PanelInstance[Any, Any]]:
    return [p.model_copy(update={"name": new_name}) if p.name == old_name else p for p in panels]


def _register_rename(app: Dash) -> None:
    @app.callback(
        Output(RENAME_PANEL_MODAL_ID, "opened", allow_duplicate=True),
        Output(RENAME_PANEL_TARGET_ID, "data"),
        Output(RENAME_PANEL_NAME_INPUT_ID, "value"),
        Output(RENAME_PANEL_ERROR_ID, "children", allow_duplicate=True),
        Input(_panel_actions.PANEL_COMMAND.of(_panel_actions.PanelCommand.RENAME), "data"),
        prevent_initial_call=True,
    )
    def open_rename_panel_modal(data: dict[str, Any]) -> tuple[bool, str, str, str]:
        panel_name = _panel_actions.PanelCommandRequest.model_validate(data).panel
        return True, panel_name, panel_name, ""

    @app.callback(
        Output(ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(RENAME_PANEL_MODAL_ID, "opened", allow_duplicate=True),
        Output(RENAME_PANEL_ERROR_ID, "children", allow_duplicate=True),
        Input(RENAME_PANEL_SAVE_ID, "n_clicks"),
        _RenamePanelCtx.states(),
        prevent_initial_call=True,
        running=busy_while_running(RENAME_PANEL_SAVE_ID),
    )
    def rename_panel(
        n_clicks: int, states: dict[str, Any]
    ) -> tuple[Any, str | NoUpdate, bool | NoUpdate, str]:
        rename_ctx = _RenamePanelCtx.model_validate(states)
        old_name = rename_ctx.old_name
        if not n_clicks or not old_name:
            raise PreventUpdate
        new_name = (rename_ctx.new_name or "").strip()
        if not new_name:
            return no_update, no_update, no_update, "Panel name cannot be empty"

        curr_page = page_model.BasicExperimentPage.model_validate_json(rename_ctx.page_json)
        if page_model.panel_name_taken(curr_page.panels, new_name, ignore=old_name):
            return no_update, no_update, no_update, f"A panel named {new_name!r} already exists"

        # Carry the rename into the open panels too, so a currently-open panel doesn't appear to
        # collapse just because its name changed underneath it.
        opened = Paging.model_validate_json(rename_ctx.paging_json).open_panels
        page, container = edits.commit(
            rename_ctx.page_json,
            rename_ctx.paging_json,
            edits.PageEdit(
                panels=lambda panels: _panels_with_renamed_panel(
                    panels, old_name=old_name, new_name=new_name
                ),
                open_panels=None if opened is None else [new_name if v == old_name else v for v in opened],
            ),
        )
        return container, page.model_dump_json(), False, ""

    @app.callback(
        Output(RENAME_PANEL_MODAL_ID, "opened", allow_duplicate=True),
        Input(RENAME_PANEL_CANCEL_ID, "n_clicks"),
        prevent_initial_call=True,
    )
    def cancel_rename_panel(n_clicks: int) -> bool:
        if not n_clicks:
            raise PreventUpdate
        return False


def register_panel_controls_callbacks(app: Dash) -> None:
    _register_create_panel(app)
    _register_delete_chart(app)
    _register_delete_panel(app)
    _register_reorder(app)
    _register_panel_settings(app)
    _register_chart_panel_move(app)
    _register_rename(app)
    register_bulk_chart_edits(app)
    register_chart_settings(app)
