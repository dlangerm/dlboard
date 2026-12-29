"""
The sidebar of an experiment page: its runs, as a list the charts and the actions on runs are driven from.

A run has an eye, to draw it in the charts or not (saved with the view, as a selection of runs always was), and a
checkbox, to select it for the bar of actions above the list (`_run_list.RunAction`): show, hide, diff or delete the selected runs.
A Columns picker adds hyperparameters and metrics. It renders into `constants.NAVBAR_RUN_LIST_ID`, a different container
from `accordion_view`'s `METRIC_CONTENT_ID` tree; what it asks for goes through `_run_list.request_store_id`, in the page's layout.
"""

from __future__ import annotations

import hashlib
import json
import typing
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, NamedTuple

import dash_mantine_components as dmc
from dash import Dash, Input, NoUpdate, Output, State, ctx, html, no_update
from dash.dcc import Store
from dash.exceptions import PreventUpdate
from structlog.stdlib import get_logger

from dlboard import models
from dlboard.serve import Icon, get_current_user, get_data_store
from dlboard.serve import _constants as constants
from dlboard.serve._component_ids import ButtonId, DivId, PatternId, StoreId, ValueId
from dlboard.serve._grid import infer_column_dtype
from dlboard.serve._pages import _run_list
from dlboard.serve._pages._dash_helpers import (
    CallbackStates,
    notice,
    register_navigate,
    section_label,
)
from dlboard.serve._pages._experiment import _chart_view as chart_view
from dlboard.serve._pages._experiment import _ids as ids
from dlboard.serve._pages._experiment import _page_edits as edits
from dlboard.serve._pages._experiment import _page_model as page_model
from dlboard.serve._pages._experiment import _page_repository as repo
from dlboard.serve._pages._experiment._column_catalog import (
    summary_hparam_keys,
)
from dlboard.serve._pages._experiment._compare import (
    addable_comparisons,
    compare,
    compare_menu,
    pins_menu,
)
from dlboard.serve._pages._experiment._focus import experiment_href, unfocused_href
from dlboard.serve._pages._experiment._live_updates import (
    STATE_LAST_KNOWN_REVISION,
    STATE_RUN_TABLE_REVISION,
    page_revision,
)
from dlboard.serve._pages._experiment._paging import Paging
from dlboard.serve._pages._experiment._run_compare import COMPARE_MODAL_ID, COMPARE_RUNS_ID, diff_of
from dlboard.serve._pages._experiment._shown_runs import ShownRunsSettings, shown_run_ids
from dlboard.serve._pages._experiment._views import VIEW_NOTIFY_ID
from dlboard.serve._pages._pins._pin_filter import pin_filter, pin_filter_id, register_pin_filter
from dlboard.serve._pages._pins._pin_menus import pin_menu
from dlboard.serve._pages._pins._row_pins import (
    PINS_FIELD,
    experiment_pin_cells,
    pin_column_def,
    pin_or_unpin,
)
from dlboard.serve._pages._run_list import _columns, _rows
from dlboard.serve._pages._run_list._columns_picker import (
    ColumnsPickerIds,
    column_options,
    columns_picker,
    register_columns_picker,
)
from dlboard.serve._pages._run_list._delete import (
    ask_to_delete,
    delete_outputs,
    delete_shells,
    register_delete,
)
from dlboard.serve._pages._run_list._ids import navigate_id
from dlboard.serve._pages._run_list._table import grid_rows, run_grid

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import dash_ag_grid as dag
    from dash.development.base_component import Component

    from dlboard.models import DataStore, Run
    from dlboard.serve._pages._pins._pin_view import PinCell

_log = get_logger(__name__)

NAVBAR_HPARAM_DATATABLE_ID: ValueId[ids.ExperimentPage] = ValueId("navbar-hparam-datatable")
NAVBAR_HPARAM_COL_SELECT_ID: ValueId[ids.ExperimentPage] = ValueId("navbar-hparam-col-select")
NAVBAR_HPARAM_TABLE_BODY_ID: DivId[ids.ExperimentPage] = DivId("navbar-hparam-table-body")
NAVBAR_HPARAM_CONFIRM_COLS_ID: ButtonId[ids.ExperimentPage] = ButtonId("navbar-hparam-confirm-cols")
NAVBAR_HPARAM_COLUMNS_TOGGLE_ID: ButtonId[ids.ExperimentPage] = ButtonId("navbar-hparam-columns-toggle")
NAVBAR_NEWEST_RUNS_ID: ButtonId[ids.ExperimentPage] = ButtonId("navbar-newest-runs")
NAVBAR_HPARAM_APPLIED_COLS_ID: StoreId[ids.ExperimentPage] = StoreId("navbar-hparam-applied-cols")
NAVBAR_COLUMNS_PICKER = ColumnsPickerIds(
    select=NAVBAR_HPARAM_COL_SELECT_ID,
    confirm=NAVBAR_HPARAM_CONFIRM_COLS_ID,
    applied=NAVBAR_HPARAM_APPLIED_COLS_ID,
    toggle=NAVBAR_HPARAM_COLUMNS_TOGGLE_ID,
)


class _ListSlot(PatternId[ids.ExperimentPage]):
    """
    The one component of the run list's tree with this `type`.

    The list is drawn into the shell by a callback, so its parts are not always on the page, and a callback may only
    name an output that is. `all()` is that output when it may not be (a wildcard output matches none without an error);
    `of()` is the component's own id, and what a callback that only runs with the list on the page names.
    """

    KEYS: ClassVar[tuple[str, ...]] = ("slot",)

    def of(self) -> dict[str, str]:
        return {"type": self.type, "slot": "only"}


NAVBAR_HPARAM_SIGNATURE = _ListSlot("navbar-hparam-signature")
"""The digest of what the list holds, which a tick that finds it unchanged stops at."""
NAVBAR_HPARAM_STRUCTURE_ID: StoreId[ids.ExperimentPage] = StoreId("navbar-hparam-structure")
NAVBAR_RUN_HEAD = _ListSlot("navbar-run-head")
"""What is said about what is drawn (how many runs are not, the way back to the view's) and the actions on the selection."""


class _Listed(typing.NamedTuple):
    """What the table lists, read afresh on every tick that saw a change: its runs, their hyperparameters and which are drawn."""

    runs: list[Run]
    hparams: list[models.HyperParams]
    selection: _Selection
    view_id: models.ViewId | None
    """The view the page is of, which a link to a run stays in."""
    tags: Mapping[models.RunId, list[str]] = {}
    """Each run's tags (`DataStore.run_tags`)."""


def _build_hparam_rows(
    experiment_id: models.ExperimentId,
    listed: _Listed,
    hparams_by_run: dict[models.RunId, models.HyperParams],
    latest_metrics: dict[models.RunId, dict[str, float]],
    pins: Mapping[models.RunId, list[PinCell]],
) -> list[dict[str, Any]]:
    """One row per run, whether or not it has logged hyperparameters or metrics yet."""
    rows: list[dict[str, Any]] = []
    for run in listed.runs:
        row: dict[str, Any] = {
            _columns.DRAWN_FIELD: run.id in listed.selection.shown,
            _columns.FOCUSED_FIELD: run.id == listed.selection.focus,
            _columns.HREF_FIELD: experiment_href(experiment_id, view_id=listed.view_id, run_id=run.id),
            PINS_FIELD: [cell.model_dump(mode="json") for cell in pins.get(run.id, [])],
            **_columns.run_fields(run, listed.tags.get(run.id, ())),
        }
        hparam = hparams_by_run.get(run.id)
        if hparam is not None:
            row.update(hparam.hparams_dict)
        row.update(latest_metrics.get(run.id, {}))
        rows.append(row)
    return rows


def _load_hparam_view_data(
    store: DataStore[...],
    experiment_id: models.ExperimentId,
    listed: _Listed,
    selected: list[str],
    pins: Mapping[models.RunId, list[PinCell]],
) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    """
    Build displayable rows for the `listed` runs, enriched with hparams and any selected last-step metrics.

    Key *names* are what a picker offers (`summary_hparam_keys`, and a cheap `DISTINCT key` lookup of metrics), plus any
    selected key a run holds, so a column picked from an older run stays applied; metric *values* are only fetched for
    the selected metrics -- the columns the table is actually about to show. Takes what is `listed` rather than
    querying it itself: `render_navbar_hparams` already needs it to decide *whether* to call this at all (see
    `_render_signature`), on every live-update poll tick that saw a change.
    """
    hparams_by_run = {h.run_id: h for h in listed.hparams}
    held = {key for h in listed.hparams for key in h.hparams_dict}
    hparam_keys = sorted(
        {*summary_hparam_keys(store, experiment_id), *(key for key in selected if key in held)}
    )
    metric_keys = store.summarize_metric_keys(experiment_id)
    selected_metrics = set(selected)
    wanted = frozenset(selected_metrics & set(metric_keys))
    latest: dict[models.RunId, dict[str, float]] = (
        store.fetch_metrics(
            experiment_id, keys=wanted, reduction=models.MetricReduction.LATEST, run_ids=None
        ).latest_per_run()
        if wanted
        else {}
    )
    rows = _build_hparam_rows(experiment_id, listed, hparams_by_run, latest, pins)
    return hparam_keys, metric_keys, rows


def run_table_shells() -> list[Component]:
    """
    What the table's actions use that must not mount with the table.

    The store they are requested through, and the modal that asks before a delete. In the page's layout once, like every
    modal the panel area can open: a callback listening to something that mounts with the table is called as it mounts,
    though nobody asked anything.
    """
    return [
        Store(id=_run_list.request_store_id(_run_list.RunListSurface.EXPERIMENT)),
        Store(id=navigate_id(_run_list.RunListSurface.EXPERIMENT)),
        *_rows.row_update_shells(_run_list.RunListSurface.EXPERIMENT),
        *delete_shells(_run_list.RunListSurface.EXPERIMENT),
    ]


def _build_hparam_datatable(
    rows: list[dict[str, Any]],
    selected: list[str],
    picked: frozenset[models.RunId],
    *,
    table_id: str,
) -> dag.AgGrid:
    column_defs = [
        _columns.eye_column_def(_run_list.RunListSurface.EXPERIMENT),
        _columns.name_column_def(swatch=True),
        pin_column_def(),
        _columns.status_column_def(),
        _columns.row_menu_column_def(
            _run_list.RunAction.TAG, _run_list.RunAction.KEEP, _run_list.RunAction.DELETE
        ),
    ]
    return run_grid(table_id, column_defs, rows, picked, swatches=True, values=selected)


def _render_hparam_panel(
    table: Component,
    hparam_keys: list[str],
    metric_keys: list[str],
    selected: list[str],
    head: Sequence[Component],
) -> Component:
    """
    The runs table, with the bar of actions on the rows selected in it, plus a Columns picker collapsed behind an icon so it doesn't permanently eat a row above the table it configures.

    Column changes only take effect on "Apply" (not per-tick) -- computing the table involves a
    hyperparameter/metric fetch per run, so committing it once per intended change instead of once
    per checkbox click keeps a multi-column edit from queueing up a burst of redundant store reads.
    "Apply" itself only appears once the picked columns actually differ from what's applied (a
    clientside callback compares against `NAVBAR_HPARAM_APPLIED_COLS_ID`'s baseline).
    """
    applied = [k for k in selected if k in hparam_keys or k in metric_keys]
    return html.Div(
        [
            _run_list.run_list_header(
                [section_label("Runs")],
                html.Div(head, id=NAVBAR_RUN_HEAD.of(), className="dl-run-list-slot"),
                *columns_picker(NAVBAR_COLUMNS_PICKER, hparam_keys, metric_keys, applied),
            ),
            html.Div(table, id=NAVBAR_HPARAM_TABLE_BODY_ID),
        ]
    )


def _project_of(store: DataStore[...], experiment_id: models.ExperimentId) -> models.ProjectId:
    """The project an experiment is of."""
    experiment = store.get_experiment(experiment_id)
    if experiment is None:
        msg = f"Experiment {experiment_id} is gone, or is not yours to see"
        raise LookupError(msg)
    return experiment.project_id


def _run_head(
    store: DataStore[...], experiment_id: models.ExperimentId, selection: _Selection, chips: Sequence[str]
) -> list[Component]:
    """
    The parts of the list's header that change with what is drawn, compared or pinned.

    Its Pins menu, the runs logged after the drawn ones with the way back to the view's own (on a line beneath), and the bar of
    actions on the selected runs. Redrawn by the actions that change any of it, in place of the list. Read after the list's
    signature check, so a list nobody has changed reads none of the comparisons or pin counts.
    """
    surface = _run_list.RunListSurface.EXPERIMENT
    project_id = _project_of(store, experiment_id)
    drawn: list[Component] = (
        [
            dmc.Group(
                [
                    dmc.Text("Drawing the runs you picked", size="xs", c="dimmed"),
                    *(
                        [dmc.Text(f"{selection.newer_hidden} newer not drawn", size="xs", c="orange")]
                        if selection.newer_hidden
                        else []
                    ),
                    dmc.Button(
                        f"Newest {ShownRunsSettings().default_shown_runs}",
                        id=NAVBAR_NEWEST_RUNS_ID,
                        n_clicks=0,
                        variant="subtle",
                        size="compact-xs",
                    ),
                ],
                justify="space-between",
                gap="xs",
                wrap="nowrap",
                className="dl-run-list-notice",
            )
        ]
        if selection.chosen
        else []
    )
    present = {
        cell.color
        for cells in experiment_pin_cells(store, experiment_id, get_current_user().id).values()
        for cell in cells
    }
    pins = pins_menu(surface, store.pin_counts(project_id), pin_filter(surface, present, value=chips))
    return [
        *([pins] if pins is not None else []),
        *drawn,
        _run_list.action_bar(
            surface,
            compare_menu(surface, addable_comparisons(store, project_id), diff=True),
            pin_menu(surface),
            _run_list.tag_menu(surface, store, project_id),
            more=[
                *_run_list.keep_items(surface),
                dmc.MenuDivider(),
                _run_list.menu_action(
                    surface, _run_list.RunAction.DELETE, "Delete…", icon_name=Icon.DELETE, color="red"
                ),
            ],
        ),
    ]


def _head_and_signature(
    store: DataStore[...],
    page: page_model.BasicExperimentPage,
    experiment_id: models.ExperimentId,
    chips: Sequence[str],
) -> tuple[list[Component], str]:
    """
    The head as `page` draws it now, and the signature the list is drawn under.

    Nothing is focused: a draw or hide clears a focus. The action that changed what is drawn or pinned stores this signature
    itself, so the list's own render sees nothing to draw again.
    """
    ref = repo.ref_of(page)
    runs, selection, selected = _load_hparam_panel_settings(store, experiment_id, ref, None)
    hparams = list(store.fetch_hyperparams(experiment_id, run_ids=None))
    listed = _Listed(
        runs,
        hparams,
        selection,
        ref.view_id if isinstance(ref, repo.ExperimentRef) else None,
        store.run_tags(frozenset(run.id for run in runs)),
    )
    pins = experiment_pin_cells(store, experiment_id, get_current_user().id)
    return _run_head(store, experiment_id, selection, chips), _render_signature(
        experiment_id, listed, selected, pins
    )


def _head_fields(
    store: DataStore[...],
    page: page_model.BasicExperimentPage,
    experiment_id: models.ExperimentId,
    chips: Sequence[str],
) -> dict[str, Any]:
    """The head and the signature `_head_and_signature` gives, as the fields of an action's `_Outputs`."""
    head, signature = _head_and_signature(store, page, experiment_id, chips)
    return {"head": head, "signature": signature}


def _drawn_rows(
    old_drawn: frozenset[models.RunId], new_drawn: frozenset[models.RunId], focus: models.RunId | None
) -> _rows.RowUpdates:
    """
    The rows whose drawn state changed from `old_drawn` to `new_drawn`, and the focused row (if a focus was cleared), in place.

    A row is patched, not drawn again: its eye (`_drawn`) and its link's focus (`_focused`) are the only fields that change.
    """
    values: dict[models.RunId, dict[str, Any]] = {
        run: {_columns.DRAWN_FIELD: run in new_drawn} for run in old_drawn ^ new_drawn
    }
    if focus is not None:
        values.setdefault(focus, {})[_columns.FOCUSED_FIELD] = False
    return _rows.RowUpdates(
        grid=NAVBAR_HPARAM_DATATABLE_ID,
        rows=[_rows.RowUpdate(run_id=run, values=fields) for run, fields in sorted(values.items())],
    )


class _Selection(typing.NamedTuple):
    """The runs the charts draw, and whether a view selected them (rather than their being the newest)."""

    shown: frozenset[models.RunId]
    """The runs drawn: the view's own, or just the `focus`."""
    chosen: bool
    focus: models.RunId | None
    """The one run drawn instead of the view's, if the page was opened on a run that is the experiment's (`Paging.focus`)."""
    newer_hidden: int
    """Runs logged after the newest run a selection draws, which that selection leaves out. Zero without a selection."""


def _newer_hidden(runs: list[Run], shown: frozenset[models.RunId]) -> int:
    """How many runs were logged after the newest one drawn, and are not drawn: a selection made earlier leaves them out."""
    drawn = [run.created_at for run in runs if run.id in shown]
    if not drawn:
        return 0
    newest_drawn = max(drawn)
    return sum(1 for run in runs if run.id not in shown and run.created_at > newest_drawn)


def _load_hparam_panel_settings(
    store: DataStore[...], experiment_id: models.ExperimentId, ref: repo.PageRef, focus: models.RunId | None
) -> tuple[list[Run], _Selection, list[str]]:
    """
    The cheap, always-needed inputs for the navbar table: its run list and its persisted settings.

    Deliberately doesn't touch metric keys/values (`_load_hparam_view_data`, the expensive part) --
    `render_navbar_hparams` needs exactly this much to decide *whether* a re-render is even
    happening before paying for that, since it's re-evaluated on every live-update poll tick, not
    just on a real settings change.
    """
    page = repo.load_page(store, ref)
    view_shown, columns = shown_run_ids(store, experiment_id, page.document), page.document.hparam_columns
    runs = list(store.get_runs(experiment_id, limit=None, run_ids=None))
    chosen = page.document.selected_runs is not None
    focused = focus if focus in {run.id for run in runs} else None
    selection = _Selection(
        frozenset({focused}) if focused is not None else view_shown,
        chosen=chosen,
        focus=focused,
        newer_hidden=_newer_hidden(runs, view_shown) if chosen else 0,
    )
    return runs, selection, columns


def _structure_signature(
    experiment_id: models.ExperimentId,
    selected: list[str],
    hparam_keys: list[str],
    metric_keys: list[str],
    rows: list[dict[str, Any]],
) -> str:
    """
    A digest of what the grid itself is built from, which only a change of this redraws: its columns, and what a column's cells are.

    Not its runs, their values or their pins, which are rows (`apply_row_updates.js` patches those in place). The keys the
    columns picker offers are part of it, since the picker is drawn with the grid; so is the kind of value each picked column
    holds, which is read off the rows.
    """
    signed = [
        experiment_id,
        selected,
        hparam_keys,
        metric_keys,
        [infer_column_dtype(rows, key) for key in selected],
    ]
    return hashlib.sha256(json.dumps(signed, default=str).encode()).hexdigest()


def _render_signature(
    experiment_id: models.ExperimentId,
    listed: _Listed,
    selected: list[str],
    pins: Mapping[models.RunId, list[PinCell]],
) -> str:
    """
    A digest of everything `render_navbar_hparams`'s output actually depends on, as one comparable value.

    Stored in (and read back from) `NAVBAR_HPARAM_SIGNATURE`'s `dcc.Store`. A digest, not the values: they are every
    run's, and the browser only needs to hand back whether they changed (#454). Naming every tracked field in one place
    means a future addition to what this table renders from has one obvious place to also add it, instead of a
    silently-still-passing equality check against a signature nobody remembered to extend. The runs (not just
    `hparams`) must be included: a run with no hyperparameters yet still needs to appear the moment `store.get_runs`
    (queried fresh in `_load_hparam_panel_settings`, *before* this signature is even built) reports it, even though
    `hparams` itself hasn't changed -- and so must each one's status and end time, or a run finishing would never
    redraw its row.
    """
    run_states = [
        [run.id, run.status, run.ended_at.isoformat() if run.ended_at else None, listed.tags.get(run.id, [])]
        for run in listed.runs
    ]
    selection = listed.selection
    # Drawing a run (the eye) does not come through here: its action patches the rows that changed, rewrites the head, and
    # stores this signature itself (`_head_and_signature`), so the rows are not patched again for what it already did.
    signed = [
        experiment_id,
        listed.view_id,
        [[h.run_id, h.hparams_dict] for h in sorted(listed.hparams, key=lambda h: h.run_id)],
        sorted(selection.shown),
        selection.focus,
        selection.chosen,
        selection.newer_hidden,
        selected,
        run_states,
        # Pins made by other people are a change to the rows like any other, which is how a list finds them (#524).
        {run_id: [cell.model_dump(mode="json") for cell in cells] for run_id, cells in sorted(pins.items())},
    ]
    return hashlib.sha256(json.dumps(signed, sort_keys=True, default=str).encode()).hexdigest()


class _TableReads(CallbackStates):
    """What the experiment's run table is drawn from."""

    revision: Annotated[str | None, Input(STATE_LAST_KNOWN_REVISION, "data", allow_optional=True)] = None
    """The experiment's revision, which the live poll moves on: what the table holds may have changed (#454)."""
    experiment_id: Annotated[
        models.ExperimentId | None, Input(constants.STATE_EXPERIMENT_ID, "data", allow_optional=True)
    ] = None
    page_json: Annotated[str | None, Input(ids.STATE_PAGE_STORAGE, "data", allow_optional=True)] = None
    prev_signature: Annotated[
        str | None, State(NAVBAR_HPARAM_SIGNATURE.of(), "data", allow_optional=True)
    ] = None
    prev_structure: Annotated[str | None, State(NAVBAR_HPARAM_STRUCTURE_ID, "data", allow_optional=True)] = (
        None
    )
    view_id: Annotated[models.ViewId | None, State(ids.STATE_VIEW_ID, "data", allow_optional=True)] = None
    paging_json: Annotated[str | None, State(ids.PANEL_PAGING_ID, "data", allow_optional=True)] = None
    selected_rows: Annotated[
        list[dict[str, Any]] | dict[str, Any] | None,
        State(NAVBAR_HPARAM_DATATABLE_ID, "selectedRows", allow_optional=True),
    ] = None
    chips: Annotated[
        list[str] | None,
        State(pin_filter_id(_run_list.RunListSurface.EXPERIMENT), "value", allow_optional=True),
    ] = None


class _DrawnTable(NamedTuple):
    """
    What `render_navbar_hparams` writes, in the order of its outputs.

    Either the table drawn again, or a value for each of the row updates, heads and signatures on the page.
    """

    table: Component | NoUpdate
    row_updates: list[dict[str, Any] | NoUpdate]
    heads: list[list[Component] | NoUpdate]
    signatures: list[str | NoUpdate]
    revision: str | None


def _register_hparam_table(app: Dash) -> None:
    @app.callback(
        Output(constants.NAVBAR_RUN_LIST_ID, "children"),
        # Where the grid is not drawn again, its rows are patched, and what is above it and what it was drawn under follow.
        Output(_rows.ROW_UPDATES.all(), "data", allow_duplicate=True),
        Output(NAVBAR_RUN_HEAD.all(), "children", allow_duplicate=True),
        Output(NAVBAR_HPARAM_SIGNATURE.all(), "data", allow_duplicate=True),
        Output(STATE_RUN_TABLE_REVISION, "data"),
        _TableReads.states(),
        prevent_initial_call=True,
    )
    def render_navbar_hparams(**states: Any) -> _DrawnTable:  # noqa: ANN401 -- validated on the first line
        reads = _TableReads.model_validate(states)
        experiment_id, page_json, view_id, paging_json = (
            reads.experiment_id,
            reads.page_json,
            reads.view_id,
            reads.paging_json,
        )
        prev_signature, prev_structure, selected_rows, chips = (
            reads.prev_signature,
            reads.prev_structure,
            reads.selected_rows,
            reads.chips,
        )
        if experiment_id is None:
            raise PreventUpdate

        store = get_data_store()
        # `page_json` (this callback's own `STATE_PAGE_STORAGE` trigger) is the freshest known page,
        # ahead of `STATE_VIEW_ID` when a structural edit just branched into a new view of its own
        # (`_page_repository.save_page`) -- reading `view_id` instead here would still find
        # the page that edit branched *away* from, since `sync_view_after_edit` only catches
        # `STATE_VIEW_ID` up to it a separate, slightly later round trip.
        ref = (
            repo.ref_of(page_model.BasicExperimentPage.model_validate_json(page_json))
            if page_json is not None
            else repo.ExperimentRef(experiment_id, view_id)
        )
        focus = Paging.model_validate_json(paging_json).focus if paging_json is not None else None
        # Read before the runs, so the table never says it is newer than what it lists: a poll finding the experiment past this
        # draws it again (`STATE_RUN_TABLE_REVISION`).
        experiment = store.get_experiment(experiment_id)
        read_at = page_revision([experiment]) if experiment is not None else None
        runs, selection, selected = _load_hparam_panel_settings(store, experiment_id, ref, focus)
        # `STATE_PAGE_STORAGE` changes on *every* page-settings write -- a tab switch, a panel
        # rename, a drag-reorder, none of which this table cares about -- so rebuilding on it
        # unconditionally (tearing down and remounting the ag-grid) flickered on every one of
        # those, not just an actual run-selection/column change. Skip the (expensive, chart-
        # remounting) rebuild unless the specific settings this table renders actually changed --
        # see `_render_signature` for exactly what "changed" is measured against.
        #
        # Checked *before* `_load_hparam_view_data` below (not after): the revision moves on every
        # live-update poll tick that finds *any* change in the experiment, metrics included -- so
        # this callback re-fires roughly as often as metrics get flushed during active training,
        # not just when a run/hparam/column-selection actually changes. `_load_hparam_view_data`'s
        # key reads and (if a metric column is selected) latest-value read would otherwise run on
        # every one of those ticks only to almost always find the signature unchanged below anyway.
        # The runs and their hyperparameters are enough to detect every case this table needs to
        # react to, so the rest only runs on the ticks that actually need a re-render.
        hparams = list(store.fetch_hyperparams(experiment_id, run_ids=None))
        # The view of the freshest page, not `STATE_VIEW_ID`: after an edit that branched into a view that store is a round trip behind,
        # and a link to a run must stay in the view the charts are in.
        listed = _Listed(
            runs,
            hparams,
            selection,
            ref.view_id if isinstance(ref, repo.ExperimentRef) else None,
            store.run_tags(frozenset(run.id for run in runs)),
        )
        pins = experiment_pin_cells(store, experiment_id, get_current_user().id)
        signature = _render_signature(experiment_id, listed, selected, pins)
        _log.debug(
            "Run table of experiment %s read %d runs at revision %s, on %s",
            experiment_id,
            len(runs),
            read_at,
            ctx.triggered_id,
        )
        matched_rows, matched_head, matched_signature = typing.cast("list[list[Any]]", ctx.outputs_list)[1:4]
        as_it_was = _DrawnTable(
            table=no_update,
            row_updates=[no_update] * len(matched_rows),
            heads=[no_update] * len(matched_head),
            signatures=[no_update] * len(matched_signature),
            revision=read_at,
        )
        if signature == prev_signature:
            return as_it_was

        hparam_keys, metric_keys, rows = _load_hparam_view_data(store, experiment_id, listed, selected, pins)
        # The chips are what the grid is filtered to, kept across a change of what is above it.
        head = _run_head(store, experiment_id, selection, chips or [])

        structure = _structure_signature(experiment_id, selected, hparam_keys, metric_keys, rows)
        if structure == prev_structure:
            # The grid is built from the same columns: a run that started, finished or was pinned is a change to its rows, made in
            # place so the list keeps its scroll, sort, filters and the selection being made in it (#513). What is said above it,
            # and what it was last drawn under, are in the grid's tree: wildcard outputs, which are there to be written (one each).
            rows_in_place = _rows.RowUpdates(
                grid=NAVBAR_HPARAM_DATATABLE_ID, replace=grid_rows(rows, swatches=True)
            )
            return as_it_was._replace(
                row_updates=[rows_in_place.dump()] * len(matched_rows),
                heads=[head] * len(matched_head),
                signatures=[signature] * len(matched_signature),
            )
        # Selecting runs is work in progress, and the table is drawn again when the columns change under it: what was selected
        # stays so.
        picked = _run_list.selected_run_ids(selected_rows)
        drawn = dmc.Stack(
            [
                _render_hparam_panel(
                    _build_hparam_datatable(rows, selected, picked, table_id=NAVBAR_HPARAM_DATATABLE_ID),
                    hparam_keys,
                    metric_keys,
                    selected,
                    head,
                ),
                Store(id=NAVBAR_HPARAM_SIGNATURE.of(), data=signature),
                Store(id=NAVBAR_HPARAM_STRUCTURE_ID, data=structure),
            ],
            gap="xs",
        )
        return as_it_was._replace(table=drawn)

    register_columns_picker(app, NAVBAR_COLUMNS_PICKER)

    @app.callback(
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Input(NAVBAR_HPARAM_CONFIRM_COLS_ID, "n_clicks", allow_optional=True),
        State(NAVBAR_HPARAM_COL_SELECT_ID, "value", allow_optional=True),
        State(ids.STATE_PAGE_STORAGE, "data"),
        prevent_initial_call=True,
    )
    def persist_selected_hparam_cols(n_clicks: int | None, selected: list[str] | None, page_json: str) -> str:
        if not n_clicks:
            raise PreventUpdate
        store = get_data_store()
        # `ref_of`, not `STATE_VIEW_ID` -- see `render_navbar_hparams`'s own comment on why.
        curr_page = page_model.BasicExperimentPage.model_validate_json(page_json)
        page = repo.save_document_settings(
            store,
            repo.ref_of(curr_page),
            page_model.DocumentSettings(hparam_columns=selected or []),
        )
        return page.model_dump_json()


class _Newest(edits.ChartsOnScreen):
    """What `show_newest_runs` reads: the click, the page and paging it is made on, and the charts it redraws."""

    clicks: Annotated[int | None, Input(NAVBAR_NEWEST_RUNS_ID, "n_clicks", allow_optional=True)]
    page_json: Annotated[str, State(ids.STATE_PAGE_STORAGE, "data")]
    paging_json: Annotated[str, State(ids.PANEL_PAGING_ID, "data")]
    chips: Annotated[
        list[str] | None,
        State(pin_filter_id(_run_list.RunListSurface.EXPERIMENT), "value", allow_optional=True),
    ]


class _NewestDrawn(NamedTuple):
    """The newest runs drawn: each field is an output of `show_newest_runs`, in its order."""

    page_json: str
    bodies: edits.ChartBodies
    row_updates: dict[str, Any]
    head: list[Component]
    signature: str


def _register_newest_runs(app: Dash) -> None:
    @app.callback(
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(chart_view.CHART_BODY.all(), "children", allow_duplicate=True),
        Output(_rows.row_updates_id(_run_list.RunListSurface.EXPERIMENT), "data", allow_duplicate=True),
        Output(NAVBAR_RUN_HEAD.of(), "children", allow_duplicate=True),
        Output(NAVBAR_HPARAM_SIGNATURE.of(), "data", allow_duplicate=True),
        _Newest.states(),
        prevent_initial_call=True,
    )
    def show_newest_runs(
        **states: Any,  # noqa: ANN401 -- validated on the first line
    ) -> _NewestDrawn:
        """Go back to drawing the newest runs, redrawing in place just the charts that changes (#616)."""
        newest = _Newest.model_validate(states)
        if not newest.clicks:
            raise PreventUpdate
        store = get_data_store()
        ref = repo.ref_of(page_model.BasicExperimentPage.model_validate_json(newest.page_json))
        before = repo.load_page(store, ref)
        experiment_id = before.experiment_id
        # Nothing to go back from; or a comparison, whose runs are the ones added to it, never the newest.
        if before.document.selected_runs is None or experiment_id is None:
            raise PreventUpdate
        paging = Paging.model_validate_json(newest.paging_json)
        shown_before = shown_run_ids(store, experiment_id, before.document, paging.focus)
        page = edits.save_edit(
            newest.page_json,
            edits.PageEdit(document=page_model.DocumentSettings(selected_runs=None, excluded_runs=[])),
        )
        shown_now = shown_run_ids(store, experiment_id, page.document)
        bodies = newest.redraw(store, page, paging).bodies
        head, signature = _head_and_signature(store, page, experiment_id, newest.chips or [])
        return _NewestDrawn(
            page_json=page.model_dump_json(),
            bodies=bodies,
            row_updates=_drawn_rows(shown_before, shown_now, paging.focus).dump(),
            head=head,
            signature=signature,
        )


class _Outputs(NamedTuple):
    """What `act_on_runs` changes on the page, in the order of its outputs: whatever it leaves out stays as it was."""

    page_json: str | NoUpdate = no_update
    bodies: edits.ChartBodies | None = None
    """The charts redrawn in place (`ChartsOnScreen.redraw`), one value for each chart on screen; `None` leaves them be."""
    notices: list[dict[str, Any]] | NoUpdate | None = no_update
    delete_opened: bool | NoUpdate = no_update
    delete_body: str | NoUpdate = no_update
    delete_pending: list[models.RunId] | NoUpdate = no_update
    diff_runs: list[str] | NoUpdate = no_update
    diff_opened: bool | NoUpdate = no_update
    row_updates: dict[str, Any] | NoUpdate | None = no_update
    head: list[Component] | NoUpdate = no_update
    signature: str | NoUpdate = no_update
    destination: str | NoUpdate = no_update

    def outputs(self, charts: edits.ChartsOnScreen) -> _Outputs:
        """These, with a value for each of the `charts` on screen."""
        return self if self.bodies is not None else self._replace(bodies=charts.unchanged())


class _Act(edits.ChartsOnScreen):
    """What `act_on_runs` reads: the request, the page and paging it is made on, and the charts it redraws."""

    request: Annotated[
        dict[str, Any] | None, Input(_run_list.request_store_id(_run_list.RunListSurface.EXPERIMENT), "data")
    ]
    page_json: Annotated[str, State(ids.STATE_PAGE_STORAGE, "data")]
    paging_json: Annotated[str, State(ids.PANEL_PAGING_ID, "data")]
    experiment_id: Annotated[models.ExperimentId, State(constants.STATE_EXPERIMENT_ID, "data")]
    chips: Annotated[
        list[str] | None,
        State(pin_filter_id(_run_list.RunListSurface.EXPERIMENT), "value", allow_optional=True),
    ]


def _draw_or_hide(store: DataStore[...], request: _run_list.RunActionRequest, act: _Act) -> _Outputs:
    """
    Draw or hide the requested runs: the view's selection of runs, saved with it, so it is the same for everyone who opens it.

    Always from the view's own runs, never from one focused run (`Paging.focus`): a link to a run is how someone looks at
    it, and drawing another beside it is then a change to what the view draws, which leaves the focus.

    Only the charts whose data that changes are drawn again, in place (#616): the panels stay as they are, and nothing
    covers them while it happens (#627). Leaving a focus goes to the view's own address, where the page is drawn again.
    """
    document = repo.load_page(
        store, repo.ref_of(page_model.BasicExperimentPage.model_validate_json(act.page_json))
    ).document
    paging = Paging.model_validate_json(act.paging_json)
    asked = frozenset(
        run.id for run in store.get_runs(act.experiment_id, limit=None, run_ids=request.run_ids)
    )
    drawn = shown_run_ids(store, act.experiment_id, document)
    now = drawn | asked if request.action is _run_list.RunAction.DRAW else drawn - asked
    # What the list shows now: a focused run (`?run=`) or the view's runs, whichever is drawn.
    shown_before = shown_run_ids(store, act.experiment_id, document, paging.focus)
    if now == drawn and paging.focus is None:
        raise PreventUpdate
    cap = ShownRunsSettings().max_shown_runs
    if len(now) > cap:
        return _Outputs(
            notices=notice(
                "Too many runs to draw", f"A view draws at most {cap} runs. Hide some to draw others."
            )
        )
    # A selection replaces what a view left out before selections existed, so that is cleared with it.
    edit = edits.PageEdit(document=page_model.DocumentSettings(selected_runs=sorted(now), excluded_runs=[]))
    page = edits.save_edit(act.page_json, edit)
    if paging.focus is not None:
        # Leaving a focus goes to the view's own address, as the banner's link does, which draws it with this edit's
        # runs. Not the panel area as an `Output`: Dash counts a callback as loading every output it declares for as
        # long as it runs, so the common redraw in place would show the panel area's loader over every chart (#627).
        return _Outputs(page_json=page.model_dump_json(), destination=unfocused_href(act.experiment_id, page))
    bodies = act.redraw(store, page, paging).bodies
    return _Outputs(
        page_json=page.model_dump_json(),
        bodies=bodies,
        row_updates=_drawn_rows(shown_before, now, paging.focus).dump(),
        **_head_fields(store, page, act.experiment_id, act.chips or []),
    )


def _compare(request: _run_list.RunActionRequest, act: _Act) -> _Outputs:
    """Start a comparison of the requested runs, or add them to one, and go to it."""
    store = get_data_store()
    layout = repo.load_page(
        store, repo.ref_of(page_model.BasicExperimentPage.model_validate_json(act.page_json))
    )
    compared = compare(request, project_id=_project_of(store, act.experiment_id), layout=layout)
    return _Outputs(
        destination=no_update if compared.destination is None else compared.destination,
        notices=no_update if compared.notice is None else compared.notice,
    )


def _diff(request: _run_list.RunActionRequest) -> _Outputs:
    """Open the A/B diff on the requested runs, if there are few enough to read side by side (`diff_of`)."""
    diff = diff_of(request.run_ids)
    if diff.runs is None:
        return _Outputs(notices=diff.notice)
    return _Outputs(diff_runs=diff.runs, diff_opened=True)


def _register_run_actions(app: Dash) -> None:
    @app.callback(
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(chart_view.CHART_BODY.all(), "children", allow_duplicate=True),
        Output(VIEW_NOTIFY_ID, "sendNotifications", allow_duplicate=True),
        *delete_outputs(_run_list.RunListSurface.EXPERIMENT),
        Output(COMPARE_RUNS_ID, "value", allow_duplicate=True),
        Output(COMPARE_MODAL_ID, "opened", allow_duplicate=True),
        Output(_rows.row_updates_id(_run_list.RunListSurface.EXPERIMENT), "data", allow_duplicate=True),
        Output(NAVBAR_RUN_HEAD.of(), "children", allow_duplicate=True),
        Output(NAVBAR_HPARAM_SIGNATURE.of(), "data", allow_duplicate=True),
        Output(navigate_id(_run_list.RunListSurface.EXPERIMENT), "data"),
        _Act.states(),
        prevent_initial_call=True,
    )
    def act_on_runs(
        **states: Any,  # noqa: ANN401 -- validated on the first line
    ) -> _Outputs:
        act = _Act.model_validate(states)
        if act.request is None:
            raise PreventUpdate
        request = _run_list.RunActionRequest.model_validate(act.request)
        match request.action:
            case _run_list.RunAction.DRAW | _run_list.RunAction.HIDE:
                return _draw_or_hide(get_data_store(), request, act).outputs(act)
            case _run_list.RunAction.DIFF:
                return _diff(request).outputs(act)
            case _run_list.RunAction.DELETE:
                asked = ask_to_delete(request.run_ids)
                return _Outputs(
                    delete_opened=asked.opened, delete_body=asked.body, delete_pending=asked.pending
                ).outputs(act)
            case _run_list.RunAction.PIN | _run_list.RunAction.UNPIN:
                pinned = pin_or_unpin(
                    request, NAVBAR_HPARAM_DATATABLE_ID, _run_list.RunListSurface.EXPERIMENT
                )
                page = page_model.BasicExperimentPage.model_validate_json(act.page_json)
                return _Outputs(
                    row_updates=pinned.rows,
                    notices=pinned.notice,
                    **_head_fields(get_data_store(), page, act.experiment_id, act.chips or []),
                ).outputs(act)
            case (
                _run_list.RunAction.COMPARE_NEW
                | _run_list.RunAction.COMPARE_ADD
                | _run_list.RunAction.COMPARE_PINS
            ):
                return _compare(request, act).outputs(act)
            case (
                _run_list.RunAction.KEEP
                | _run_list.RunAction.RELEASE
                | _run_list.RunAction.TAG
                | _run_list.RunAction.UNTAG
            ):
                # As a pin: the rows are patched, and the signature stored, or the list would be drawn again for the
                # tags it already shows, as the write moves the experiment on, losing the selection and the filter.
                marked = _run_list.mark_runs(request, NAVBAR_HPARAM_DATATABLE_ID)
                page = page_model.BasicExperimentPage.model_validate_json(act.page_json)
                return _Outputs(
                    row_updates=marked.rows or no_update,
                    notices=marked.notice,
                    **_head_fields(get_data_store(), page, act.experiment_id, act.chips or []),
                ).outputs(act)
            case _run_list.RunAction.REMOVE:
                # Only a comparison holds runs that can be taken out of it.
                raise PreventUpdate

    register_delete(app, _run_list.RunListSurface.EXPERIMENT, notify=VIEW_NOTIFY_ID)


def _register_column_search(app: Dash) -> None:
    @app.callback(
        Output(NAVBAR_HPARAM_COL_SELECT_ID, "data"),
        Input(NAVBAR_HPARAM_COL_SELECT_ID, "searchValue"),
        State(NAVBAR_HPARAM_COL_SELECT_ID, "value"),
        State(constants.STATE_EXPERIMENT_ID, "data"),
        prevent_initial_call=True,
    )
    def search_columns(
        search: str | None, picked: list[str] | None, experiment_id: models.ExperimentId
    ) -> list[dict[str, Any]]:
        """The Columns picker's options for what is typed in it, searched on the server."""
        store = get_data_store()
        return column_options(
            summary_hparam_keys(store, experiment_id),
            store.summarize_metric_keys(experiment_id),
            search=search or "",
            keep=picked or (),
        )


def register_runs_table_callbacks(app: Dash) -> None:
    _register_hparam_table(app)
    _register_newest_runs(app)
    _run_list.register_run_list(app, _run_list.RunListSurface.EXPERIMENT, NAVBAR_HPARAM_DATATABLE_ID)
    register_navigate(app, navigate_id(_run_list.RunListSurface.EXPERIMENT))
    _rows.register_row_updates(app, _run_list.RunListSurface.EXPERIMENT)
    register_pin_filter(app, _run_list.RunListSurface.EXPERIMENT, NAVBAR_HPARAM_DATATABLE_ID)
    _register_run_actions(app)
    _register_column_search(app)
