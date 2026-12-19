"""
The comparison's runs, as the run list in the sidebar: whose each is, which are drawn, and the actions on the selected ones.

Which runs are drawn is the viewer's choice (`Paging.hidden`), like the tab they are on: hiding one saves nothing, so it never
forks a shared comparison for the people looking at it together. Taking a run out is a change to the comparison itself, which
only its owner and, if it is shared, a project's editors can make (`can_change_comparison_runs`), so everyone else is not
offered it. Neither saves the page: hiding a run redraws in place the charts whose data it changes (`ChartsOnScreen`), and
taking one out draws the page again (`_page_edits.refresh`).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import dash_mantine_components as dmc
import pendulum
from dash import Dash, Input, Output, State, html, no_update
from dash.dcc import Store
from dash.exceptions import PreventUpdate

from dlboard import models
from dlboard.serve import ClientsideScript, Icon, get_current_user, get_data_store, icon
from dlboard.serve import _constants as constants
from dlboard.serve._component_ids import DivId
from dlboard.serve._pages import _dash_helpers, _run_list
from dlboard.serve._pages._comparison import _ids as ids
from dlboard.serve._pages._dataframe_helpers import experiment_display_name
from dlboard.serve._pages._experiment import _chart_view as chart_view
from dlboard.serve._pages._experiment import _ids as experiment_ids
from dlboard.serve._pages._experiment import _page_edits as edits
from dlboard.serve._pages._experiment import _page_model as page_model
from dlboard.serve._pages._experiment import _page_repository as repo
from dlboard.serve._pages._experiment._column_catalog import ColumnCatalog
from dlboard.serve._pages._experiment._compare import (
    addable_comparisons,
    compare,
    compare_menu,
    compare_pins_menu,
)
from dlboard.serve._pages._experiment._focus import experiment_href
from dlboard.serve._pages._experiment._paging import Paging
from dlboard.serve._pages._experiment._run_compare import COMPARE_MODAL_ID, COMPARE_RUNS_ID, diff_of
from dlboard.serve._pages._experiment._views import VIEW_NOTIFY_ID
from dlboard.serve._pages._pins._pin_filter import pin_filter, register_pin_filter
from dlboard.serve._pages._pins._pin_menus import pin_menus
from dlboard.serve._pages._pins._row_pins import PINS_FIELD, pin_cells_by_run, pin_column_def, pin_or_unpin
from dlboard.serve._pages._run_list import _columns
from dlboard.serve._pages._run_list import _rows as run_rows
from dlboard.serve._pages._run_list._bar import register_click_gate
from dlboard.serve._pages._run_list._columns_picker import (
    ColumnsPickerIds,
    column_options,
    columns_picker,
    register_columns_picker,
)
from dlboard.serve._pages._run_list._ids import navigate_id
from dlboard.serve._pages._run_list._table import run_grid

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from dash.development.base_component import Component

    from dlboard.models import DataStore, Run
    from dlboard.serve._pages._pins._pin_view import PinCell

_FOLLOW_FORK_JS = ClientsideScript(Path(__file__).with_name("follow_fork.js"))
_HIDDEN_COUNT_ID: DivId[ids.ComparisonPage] = DivId("comparison-members-hidden")
"""How many runs the list holds and how many are hidden: patched in place when a run is hidden or shown."""

COMPARISON_COLUMNS_PICKER = ColumnsPickerIds(
    select=ids.COLUMNS_SELECT_ID,
    confirm=ids.COLUMNS_CONFIRM_ID,
    applied=ids.COLUMNS_APPLIED_ID,
    toggle=ids.COLUMNS_TOGGLE_ID,
)


def add_runs_button() -> Component:
    """The button above the list of runs that opens the modal to add runs in."""
    return dmc.Button(
        "Add runs",
        id=ids.ADD_RUNS_OPEN_ID,
        n_clicks=0,
        leftSection=icon(Icon.ADD),
        size="compact-xs",
        variant="light",
    )


def membership_changed(page_json: str, paging_json: str) -> tuple[Component, str, int]:
    """The page after a change to its runs: the panel area and the page's JSON drawn again, saving nothing, and when."""
    page, container = edits.refresh(page_json, paging_json)
    return container, page.model_dump_json(), pendulum.now("UTC").int_timestamp * 1000


def _rows(
    store: DataStore[...],
    runs: list[Run],
    page: page_model.BasicExperimentPage,
    hidden: frozenset[int],
    pins: Mapping[int, list[PinCell]],
) -> list[dict[str, Any]]:
    """
    A row for each run, with the hyperparameters the page's Columns setting chose.

    Across experiments the config is often what tells one run of a name from another.
    """
    experiments = {
        experiment.id: experiment
        for experiment_id in {run.experiment_id for run in runs}
        if (experiment := store.get_experiment(experiment_id)) is not None
    }
    columns = page.document.hparam_columns
    by_experiment: dict[int, set[int]] = {}
    for run in runs:
        by_experiment.setdefault(run.experiment_id, set()).add(run.id)
    hparams = {
        h.run_id: h.hparams_dict
        for experiment_id, run_ids in by_experiment.items()
        for h in (store.fetch_hyperparams(experiment_id, run_ids=frozenset(run_ids)) if columns else [])
    }
    # A column is a hyperparameter or the latest value of a metric, whichever the experiments it is of logged under its name.
    latest: dict[int, dict[str, float]] = {}
    for experiment_id, run_ids in by_experiment.items():
        metric_columns = frozenset(columns) & frozenset(store.summarize_metric_keys(experiment_id))
        if metric_columns:
            latest |= store.fetch_metrics(
                experiment_id,
                keys=metric_columns,
                reduction=models.MetricReduction.LATEST,
                run_ids=frozenset(run_ids),
            ).latest_per_run()
    values = {run.id: hparams.get(run.id, {}) | latest.get(run.id, {}) for run in runs}
    tags = store.run_tags(frozenset(values))
    return [
        {
            **_columns.run_fields(run, tags.get(run.id, ())),
            _columns.DRAWN_FIELD: run.id not in hidden,
            _columns.HREF_FIELD: experiment_href(run.experiment_id, run_id=run.id),
            _columns.EXPERIMENT_FIELD: experiment_display_name(experiments[run.experiment_id]),
            PINS_FIELD: [cell.model_dump(mode="json") for cell in pins.get(run.id, [])],
            **{column: values[run.id].get(column) for column in columns},
        }
        for run in runs
        if run.experiment_id in experiments
    ]


def _signature(rows: list[dict[str, Any]], offered: Sequence[object], *, can_edit: bool) -> str:
    """A digest of everything the list is drawn from, so a tab switch does not draw it again."""
    return hashlib.sha256(
        json.dumps([rows, offered, can_edit], sort_keys=True, default=str).encode()
    ).hexdigest()


def _project_of(page: page_model.BasicExperimentPage) -> int:
    """The project a comparison is of: every comparison is one project's, which it is stored under."""
    if page.project_id is None:
        msg = f"page {page.id} is not a project's comparison"
        raise ValueError(msg)
    return page.project_id


def render_members(
    store: DataStore[...],
    page: page_model.BasicExperimentPage,
    hidden: frozenset[int],
    picked: frozenset[int],
    *,
    prev_signature: str | None,
) -> Component | None:
    """
    The sidebar of the comparison `page`, or `None` if it is as it was drawn (`prev_signature`).

    `picked` are the runs selected in the list, which stay so when it is drawn again.
    """
    runs = store.comparison_runs(page.id)
    pins = pin_cells_by_run(store, [run.id for run in runs], get_current_user().id)
    can_edit = store.can_change_comparison_runs(page.id)
    project_id = _project_of(page)
    addable = addable_comparisons(store, project_id)
    counts = store.pin_counts(project_id)
    rows = _rows(store, runs, page, hidden, pins)
    signature = _signature(
        rows,
        [[[c.id, c.name] for c in addable], sorted((color.value, n) for color, n in counts.items())],
        can_edit=can_edit,
    )
    if signature == prev_signature:
        return None
    columns = page.document.hparam_columns
    catalog = ColumnCatalog.of_page(store, page)
    actions = [
        _run_list.simple_action(
            _run_list.RunListSurface.COMPARISON, _run_list.RunAction.DRAW, "Show", icon_name=Icon.EYE
        ),
        _run_list.simple_action(
            _run_list.RunListSurface.COMPARISON, _run_list.RunAction.HIDE, "Hide", icon_name=Icon.EYE_OFF
        ),
        _run_list.simple_action(
            _run_list.RunListSurface.COMPARISON, _run_list.RunAction.DIFF, "Diff", icon_name=Icon.COMPARE
        ),
        *pin_menus(_run_list.RunListSurface.COMPARISON),
        compare_menu(_run_list.RunListSurface.COMPARISON, addable, current=page.id, here=can_edit),
        *_run_list.mark_actions(_run_list.RunListSurface.COMPARISON, store, project_id),
        *(
            [
                _run_list.simple_action(
                    _run_list.RunListSurface.COMPARISON,
                    _run_list.RunAction.REMOVE,
                    "Remove",
                    icon_name=Icon.CLOSE,
                )
            ]
            if can_edit
            else []
        ),
    ]
    return html.Div(
        [
            dmc.Group(
                [
                    dmc.Group(
                        [
                            _dash_helpers.section_label("Runs"),
                            dmc.Text(
                                _hidden_count(
                                    len(rows), len([r for r in rows if not r[_columns.DRAWN_FIELD]])
                                ),
                                id=_HIDDEN_COUNT_ID,
                                size="xs",
                                c="dimmed",
                            ),
                        ],
                        gap="xs",
                    ),
                    dmc.Group(
                        [
                            *([add_runs_button()] if can_edit else []),
                            *columns_picker(
                                COMPARISON_COLUMNS_PICKER,
                                catalog.hparams,
                                catalog.metrics,
                                [k for k in columns if k in catalog.hparams or k in catalog.metrics],
                            ),
                        ],
                        gap="xs",
                    ),
                ],
                justify="space-between",
            ),
            compare_pins_menu(_run_list.RunListSurface.COMPARISON, counts, here=can_edit),
            _run_list.action_bar(_run_list.RunListSurface.COMPARISON, *actions),
            pin_filter(
                _run_list.RunListSurface.COMPARISON, {cell.color for cells in pins.values() for cell in cells}
            ),
            run_grid(
                ids.COMPARISON_GRID_ID,
                [
                    _columns.eye_column_def(),
                    _columns.name_column_def(swatch=True),
                    pin_column_def(),
                    _columns.status_column_def(),
                ],
                rows,
                picked,
                swatches=True,
                values=columns,
            )
            if rows
            else dmc.Text(
                "No runs yet. Add some from the pinned runs of the project, or from an experiment.",
                size="sm",
                c="dimmed",
            ),
            Store(id=ids.MEMBERS_SIGNATURE_ID, data=signature),
        ],
        className="dl-pinned-runs",
    )


def members_shells() -> list[Component]:
    """What the list needs in the page itself, not in the list: its request store, and the stores its actions write."""
    return [
        Store(id=_run_list.request_store_id(_run_list.RunListSurface.COMPARISON)),
        Store(id=navigate_id(_run_list.RunListSurface.COMPARISON)),
        Store(id=ids.MEMBERS_REVISION_ID),
        Store(id=ids.COLUMNS_APPLY_REQUEST_ID),
        *run_rows.row_update_shells(_run_list.RunListSurface.COMPARISON),
    ]


class _Draw(_dash_helpers.CallbackStates):
    """
    What draws the list: the comparison the page is of, and when its runs or what is hidden last changed.

    Only ids a comparison page alone has are listened to: the page and paging stores are the experiment page's too, and a
    callback listening to them would be called there, to draw a comparison's runs into an experiment's sidebar.
    """

    comparison: Annotated[int | None, Input(ids.COMPARISON_ID_STORE, "data", allow_optional=True)]
    revision: Annotated[int | None, Input(ids.MEMBERS_REVISION_ID, "data", allow_optional=True)]
    page_json: Annotated[str | None, State(experiment_ids.STATE_PAGE_STORAGE, "data", allow_optional=True)]
    paging_json: Annotated[str | None, State(experiment_ids.PANEL_PAGING_ID, "data", allow_optional=True)]
    selected: Annotated[
        list[dict[str, Any]] | dict[str, Any] | None,
        State(ids.COMPARISON_GRID_ID, "selectedRows", allow_optional=True),
    ]
    signature: Annotated[str | None, State(ids.MEMBERS_SIGNATURE_ID, "data", allow_optional=True)]


class _Act(edits.ChartsOnScreen):
    """What `act_on_members` reads: the request, the page and paging it is made on, and the charts it redraws."""

    request: Annotated[
        dict[str, Any] | None,
        Input(_run_list.request_store_id(_run_list.RunListSurface.COMPARISON), "data", allow_optional=True),
    ]
    page_json: Annotated[str, State(experiment_ids.STATE_PAGE_STORAGE, "data")]
    paging_json: Annotated[str, State(experiment_ids.PANEL_PAGING_ID, "data")]


@dataclass(frozen=True)
class _Outputs:
    """What `act_on_members` changes on the page: whatever it leaves out stays as it was."""

    container: Any = no_update
    page_json: Any = no_update
    revision: Any = no_update
    notices: Any = no_update
    row_updates: Any = no_update
    destination: Any = no_update
    diff_runs: Any = no_update
    diff_opened: Any = no_update
    bodies: list[Any] | None = None
    """The charts redrawn in place (`ChartsOnScreen.redraw`), one value for each chart on screen; `None` leaves them be."""
    paging_json: Any = no_update
    hidden_count: Any = no_update

    def outputs(self, charts: edits.ChartsOnScreen) -> tuple[Any, ...]:
        """The values, in the order of `act_on_members`'s `Output`s, for the `charts` on screen."""
        return (
            self.container,
            self.page_json,
            self.revision,
            self.notices,
            self.row_updates,
            self.destination,
            self.diff_runs,
            self.diff_opened,
            charts.unchanged() if self.bodies is None else self.bodies,
            self.paging_json,
            self.hidden_count,
        )


def _hide_or_show(request: _run_list.RunActionRequest, act: _Act) -> _Outputs:
    """
    Hide or show the requested runs in the viewer's charts: their paging, so nothing is saved.

    Only the charts whose data that changes are drawn again, in place (#616), and the list is patched, not drawn again:
    the eyes of the rows that changed, and how many are hidden. Drawn again a moment after the charts (`draw_members`),
    the list replaced a menu of its bar opened in between.
    """
    paging = Paging.model_validate_json(act.paging_json)
    hidden = (
        paging.hidden - request.run_ids
        if request.action is _run_list.RunAction.DRAW
        else paging.hidden | request.run_ids
    )
    store = get_data_store()
    shown = paging.with_hidden(hidden)
    page = repo.load_page(
        store, repo.ref_of(page_model.BasicExperimentPage.model_validate_json(act.page_json))
    )
    bodies, _ = act.redraw(store, page, shown)
    members = frozenset(run.id for run in store.comparison_runs(page.id))
    rows = run_rows.RowUpdates(
        grid=ids.COMPARISON_GRID_ID,
        rows=[
            run_rows.RowUpdate(run_id=run, values={_columns.DRAWN_FIELD: run not in hidden})
            for run in sorted((paging.hidden ^ hidden) & members)
        ],
    )
    return _Outputs(
        bodies=bodies,
        paging_json=shown.model_dump_json(),
        row_updates=rows.dump(),
        hidden_count=_hidden_count(len(members), len(hidden & members)),
    )


def _hidden_count(members: int, hidden: int) -> str:
    """How many runs the list holds, and how many of them are hidden."""
    return f"{members} · {hidden} hidden"


def _compare(request: _run_list.RunActionRequest, act: _Act) -> _Outputs:
    """Start a comparison of the requested runs from this one's layout, or add them to another, and go to it."""
    page = page_model.BasicExperimentPage.model_validate_json(act.page_json)
    # Runs added to the comparison on screen change its list, which is drawn again, and not the view: no navigation.
    editable = get_data_store().can_change_comparison_runs(page.id)
    compared = compare(
        request,
        project_id=_project_of(page),
        layout=page,
        here=page.id if editable else None,
    )
    if compared.changed:
        container, page_json, revision = membership_changed(act.page_json, act.paging_json)
        return _Outputs(container=container, page_json=page_json, revision=revision, notices=compared.notice)
    return _Outputs(
        notices=no_update if compared.notice is None else compared.notice,
        destination=no_update if compared.destination is None else compared.destination,
    )


def _remove(request: _run_list.RunActionRequest, act: _Act) -> _Outputs:
    """Take the requested runs out of the comparison, if the viewer may."""
    page = page_model.BasicExperimentPage.model_validate_json(act.page_json)
    try:
        get_data_store().remove_comparison_runs(page.id, request.run_ids)
    except PermissionError:
        refused = _dash_helpers.notice(
            "Not yours to change",
            "Only its owner, or an editor of a shared comparison, can take runs out of it.",
            color=_dash_helpers.NoticeColor.RED,
        )
        return _Outputs(notices=refused)
    container, page_json, revision = membership_changed(act.page_json, act.paging_json)
    return _Outputs(container=container, page_json=page_json, revision=revision)


def _act(request: _run_list.RunActionRequest, act: _Act) -> _Outputs:
    """What to change on the page for `request`."""
    match request.action:
        case _run_list.RunAction.DRAW | _run_list.RunAction.HIDE:
            return _hide_or_show(request, act)
        case _run_list.RunAction.REMOVE:
            return _remove(request, act)
        case _run_list.RunAction.PIN | _run_list.RunAction.UNPIN:
            pinned = pin_or_unpin(request, ids.COMPARISON_GRID_ID, _run_list.RunListSurface.COMPARISON)
            return _Outputs(notices=pinned.notice, row_updates=pinned.rows)
        case (
            _run_list.RunAction.COMPARE_NEW
            | _run_list.RunAction.COMPARE_ADD
            | _run_list.RunAction.COMPARE_PINS
        ):
            return _compare(request, act)
        case (
            _run_list.RunAction.KEEP
            | _run_list.RunAction.RELEASE
            | _run_list.RunAction.TAG
            | _run_list.RunAction.UNTAG
        ):
            marked = _run_list.mark_runs(request, ids.COMPARISON_GRID_ID)
            return _Outputs(notices=marked.notice, row_updates=marked.rows or no_update)
        case _run_list.RunAction.DIFF:
            diff = diff_of(request.run_ids)
            return _Outputs(
                notices=diff.notice or no_update,
                diff_runs=diff.runs or no_update,
                diff_opened=True if diff.runs else no_update,
            )
        case _run_list.RunAction.DELETE:
            # A comparison's runs are deleted from their experiments.
            raise PreventUpdate


def register_members_callbacks(app: Dash) -> None:
    """Draw the sidebar's list, act on the selected runs, and follow the comparison to the copy an edit forked."""
    _run_list.register_run_list(app, _run_list.RunListSurface.COMPARISON, ids.COMPARISON_GRID_ID)
    run_rows.register_row_updates(app, _run_list.RunListSurface.COMPARISON)
    _dash_helpers.register_navigate(app, navigate_id(_run_list.RunListSurface.COMPARISON))
    register_pin_filter(app, _run_list.RunListSurface.COMPARISON, ids.COMPARISON_GRID_ID)
    register_columns_picker(app, COMPARISON_COLUMNS_PICKER)
    register_click_gate(app, ids.COLUMNS_CONFIRM_ID, ids.COLUMNS_APPLY_REQUEST_ID)

    @app.callback(
        Output(ids.COLUMNS_SELECT_ID, "data"),
        Input(ids.COLUMNS_SELECT_ID, "searchValue"),
        State(ids.COLUMNS_SELECT_ID, "value"),
        State(experiment_ids.STATE_PAGE_STORAGE, "data"),
        prevent_initial_call=True,
    )
    def search_columns(search: str | None, picked: list[str] | None, page_json: str) -> list[dict[str, Any]]:
        """The picker's options for what is typed in it, searched across every experiment the comparison holds runs of."""
        catalog = ColumnCatalog.of_page(
            get_data_store(), page_model.BasicExperimentPage.model_validate_json(page_json)
        )
        return column_options(catalog.hparams, catalog.metrics, search=search or "", keep=picked or ())

    @app.callback(
        Output(experiment_ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(ids.MEMBERS_REVISION_ID, "data", allow_duplicate=True),
        Input(ids.COLUMNS_APPLY_REQUEST_ID, "data"),
        State(ids.COLUMNS_SELECT_ID, "value", allow_optional=True),
        State(experiment_ids.STATE_PAGE_STORAGE, "data"),
        prevent_initial_call=True,
    )
    def apply_columns(request: int | None, picked: list[str] | None, page_json: str) -> tuple[str, int]:
        """Save the picked columns in the comparison, or in a copy of it if it is not the viewer's (the page follows that)."""
        if request is None:
            raise PreventUpdate
        store = get_data_store()
        page = repo.save_document_settings(
            store,
            repo.ref_of(page_model.BasicExperimentPage.model_validate_json(page_json)),
            page_model.DocumentSettings(hparam_columns=picked or []),
        )
        return page.model_dump_json(), pendulum.now("UTC").int_timestamp * 1000

    @app.callback(
        Output(constants.NAVBAR_RUN_LIST_ID, "children", allow_duplicate=True),
        _Draw.states(),
        prevent_initial_call=True,
    )
    def draw_members(
        **states: Any,  # noqa: ANN401 -- validated on the first line
    ) -> Component:
        drawn = _Draw.model_validate(states)
        if drawn.page_json is None or drawn.paging_json is None:
            raise PreventUpdate
        page = page_model.BasicExperimentPage.model_validate_json(drawn.page_json)
        members = render_members(
            get_data_store(),
            page,
            Paging.model_validate_json(drawn.paging_json).hidden,
            _run_list.selected_run_ids(drawn.selected),
            prev_signature=drawn.signature,
        )
        if members is None:
            raise PreventUpdate
        return members

    @app.callback(
        Output(experiment_ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(experiment_ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(ids.MEMBERS_REVISION_ID, "data", allow_duplicate=True),
        Output(VIEW_NOTIFY_ID, "sendNotifications", allow_duplicate=True),
        Output(run_rows.row_updates_id(_run_list.RunListSurface.COMPARISON), "data", allow_duplicate=True),
        Output(navigate_id(_run_list.RunListSurface.COMPARISON), "data"),
        # The A/B diff, opened on the selected runs as an experiment's run list opens it (`diff_of`).
        Output(COMPARE_RUNS_ID, "value", allow_duplicate=True),
        Output(COMPARE_MODAL_ID, "opened", allow_duplicate=True),
        # A run hidden or shown: the charts whose data that changes, drawn again in place, and the paging (the address).
        Output(chart_view.CHART_BODY.all(), "children", allow_duplicate=True),
        Output(experiment_ids.PANEL_PAGING_ID, "data", allow_duplicate=True),
        Output(_HIDDEN_COUNT_ID, "children"),
        _Act.states(),
        prevent_initial_call=True,
    )
    def act_on_members(
        **states: Any,  # noqa: ANN401 -- validated on the first line
    ) -> tuple[Any, ...]:
        act = _Act.model_validate(states)
        if act.request is None:
            raise PreventUpdate
        return _act(_run_list.RunActionRequest.model_validate(act.request), act).outputs(act)

    app.clientside_callback(
        _FOLLOW_FORK_JS.source,
        Output(constants.LOCATION_ID, "href", allow_duplicate=True),  # always there, never written
        Input(experiment_ids.STATE_PAGE_STORAGE, "data"),
        State(ids.COMPARISON_ID_STORE, "data", allow_optional=True),
        prevent_initial_call=True,
    )
