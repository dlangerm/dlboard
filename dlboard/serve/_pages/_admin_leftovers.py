"""
The admin page's Leftovers tab: what plugins no longer installed left in the database, for an admin to delete (#813).

A plugin keeps its state in core tables, under names only it knows: work items of its kinds, settings under its keys, a
record of each of its tasks. Removed from a deployment it leaves them, unseen, and put back it finds them again: run ends
queued months ago, a retention rule that starts deleting. A name is left over when no installed plugin uses it: no task
claims the work kind (`Task.claims`), lets a request queue it (`register_work_kind`) or has it queued on a run's end
(`register_run_end_work`), no plugin has a rule for the setting key (`register_setting`), and no plugin registers the task.

What is installed is what this server says: another server of the same deployment, with a plugin this one lacks, still uses
what this one shows. So nothing is deleted on its own: an admin deletes one name at a time, having been told so.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

import dash_mantine_components as dmc
from dash import ALL, Dash, Input, Output, State, html
from dash.dcc import Store
from dash.exceptions import PreventUpdate

from dlboard.serve import get_data_store
from dlboard.serve._backend._app_slot import current_dash_app
from dlboard.serve._backend._setting_rules import SETTING_RULES
from dlboard.serve._component_ids import ButtonId, DivId, ModalId, StoreId
from dlboard.serve._custodian import get_task_store, registered_tasks
from dlboard.serve._custodian._store import RUN_END_WORK, WORK_RULES
from dlboard.serve._pages._dash_helpers import TriggeredId, busy_while_running, require_triggered_id

if TYPE_CHECKING:
    from dash.development.base_component import Component

    from dlboard.models import DataStore
    from dlboard.serve._component_ids import ValueId
    from dlboard.serve._custodian import TaskStore


class _LeftoversTab:
    """Page tag: marks a component id as belonging to the admin page's Leftovers tab."""


LEFTOVERS_TAB: Final = "leftovers"
"""The tab's value in the admin page's tabs, and in its address (`?tab=leftovers`)."""
LEFTOVERS_CONTENT_ID: DivId[_LeftoversTab] = DivId("admin-leftovers-content")
_MODAL_ID: ModalId[_LeftoversTab] = ModalId("admin-leftovers-modal")
_MODAL_TEXT_ID: DivId[_LeftoversTab] = DivId("admin-leftovers-modal-text")
_CONFIRM_ID: ButtonId[_LeftoversTab] = ButtonId("admin-leftovers-confirm")
_CANCEL_ID: ButtonId[_LeftoversTab] = ButtonId("admin-leftovers-cancel")
_PENDING_ID: StoreId[_LeftoversTab] = StoreId("admin-leftovers-pending")
_DELETE_TYPE: Final = "admin-leftovers-delete"


class LeftoverKind(StrEnum):
    """Which table a leftover is in."""

    WORK = "work"
    SETTING = "setting"
    TASK = "task"


def _label(kind: LeftoverKind) -> str:
    """What the page calls leftovers of `kind`."""
    match kind:
        case LeftoverKind.WORK:
            return "Work items"
        case LeftoverKind.SETTING:
            return "Settings"
        case LeftoverKind.TASK:
            return "Task record"


class _DeleteButton(TriggeredId):
    """A leftover's Delete button, and the delete it asks to confirm."""

    kind: LeftoverKind
    name: str


@dataclass(frozen=True)
class Leftover:
    """A name no installed plugin uses, and how many rows hold it."""

    kind: LeftoverKind
    name: str
    count: int


def leftovers(app: Dash, store: DataStore[...], tasks: TaskStore) -> list[Leftover]:
    """Every name in the database that none of `app`'s plugins uses, work first, each kind's by name."""
    registered = registered_tasks(app)
    used_work = {
        *(str(kind) for task in registered for kind in task.claims),
        *(WORK_RULES.find(app) or {}),
        *(RUN_END_WORK.find(app) or set()),
    }
    used_keys = set(SETTING_RULES.find(app) or {})
    used_tasks = {str(task.name) for task in registered}
    return [
        *(
            Leftover(LeftoverKind.WORK, kind, tasks.count_work(kind))
            for kind in sorted(tasks.work_kinds() - used_work)
        ),
        *(
            Leftover(LeftoverKind.SETTING, key, count)
            for key, count in sorted(store.scoped_setting_keys().items())
            if key not in used_keys
        ),
        *(
            Leftover(LeftoverKind.TASK, state.name, 1)
            for state in sorted(tasks.task_states(), key=lambda state: state.name)
            if state.name not in used_tasks
        ),
    ]


def drop_leftover(app: Dash, store: DataStore[...], tasks: TaskStore, kind: LeftoverKind, name: str) -> int:
    """
    Delete every row of the leftover `name`: how many there were.

    Asked again whether it is left over, so a name an installed plugin uses (a request made up, or a plugin back since the
    page was drawn) is refused, not deleted.
    """
    if not any(found.kind is kind and found.name == name for found in leftovers(app, store, tasks)):
        msg = f"Not allowed: {name!r} is not left over by a plugin no longer installed"
        raise PermissionError(msg)
    match kind:
        case LeftoverKind.WORK:
            return tasks.drop_work(name)
        case LeftoverKind.SETTING:
            return store.drop_scoped_settings(name)
        case LeftoverKind.TASK:
            tasks.drop_task_state(name)
            return 1


def _row(found: Leftover) -> Component:
    return dmc.TableTr(
        [
            dmc.TableTd(_label(found.kind)),
            dmc.TableTd(dmc.Text(found.name, ff="monospace", size="sm")),
            dmc.TableTd(f"{found.count:,}"),
            dmc.TableTd(
                dmc.Button(
                    "Delete",
                    id=_DeleteButton(type=_DELETE_TYPE, kind=found.kind, name=found.name).model_dump(
                        mode="json"
                    ),
                    color="red",
                    variant="light",
                    size="xs",
                )
            ),
        ]
    )


def _render(found: list[Leftover], *, done: str | None = None) -> Component:
    return dmc.Stack(
        [
            *([dmc.Alert(done, color="green", variant="light")] if done else []),
            dmc.Text(
                "What no plugin installed on this server uses: left by a plugin removed since, or used by one that only "
                "another server of this deployment has. Delete only what you removed for good. A plugin put back finds "
                "none of what it had.",
                size="sm",
                c="dimmed",
            ),
            dmc.Table(
                [
                    dmc.TableThead(dmc.TableTr([dmc.TableTh(head) for head in ("What", "Name", "Rows", "")])),
                    dmc.TableTbody([_row(each) for each in found]),
                ],
                highlightOnHover=True,
            )
            if found
            else dmc.Text("Nothing is left over.", size="sm"),
        ],
        gap="md",
    )


def leftovers_panel() -> Component:
    """The tab's content, and the modal that asks before a delete."""
    return html.Div(
        [
            html.Div(id=LEFTOVERS_CONTENT_ID),
            dmc.Modal(
                id=_MODAL_ID,
                title="Delete what a removed plugin left?",
                opened=False,
                children=[
                    html.Div(id=_MODAL_TEXT_ID),
                    dmc.Group(
                        [
                            dmc.Button("Cancel", id=_CANCEL_ID, variant="default"),
                            dmc.Button("Delete", id=_CONFIRM_ID, color="red"),
                        ],
                        justify="flex-end",
                        mt="sm",
                    ),
                ],
            ),
            Store(id=_PENDING_ID),
        ]
    )


def register_leftovers_tab(app: Dash, tabs: ValueId[Any]) -> None:
    """Draw the tab when `tabs` shows it, and delete what an admin confirms."""

    @app.callback(Output(LEFTOVERS_CONTENT_ID, "children"), Input(tabs, "value"))
    def render_leftovers_tab(tab: str) -> Component:
        if tab != LEFTOVERS_TAB:
            raise PreventUpdate
        try:
            return _render(leftovers(current_dash_app(), get_data_store(), get_task_store()))
        except PermissionError:
            return dmc.Text("You don't have permission to see what removed plugins left.", c="dimmed")

    @app.callback(
        Output(_MODAL_ID, "opened", allow_duplicate=True),
        Output(_MODAL_TEXT_ID, "children"),
        Output(_PENDING_ID, "data"),
        Input({"type": _DELETE_TYPE, "kind": ALL, "name": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def ask(_clicks: list[int | None]) -> tuple[bool, Component, dict[str, Any]]:
        asked = require_triggered_id(_DeleteButton)
        what = dmc.Text(
            [
                f"{_label(asked.kind)} named ",
                dmc.Code(asked.name),
                (
                    " will be deleted for good. If a server of this deployment still has the plugin they are its, "
                    "and it loses them."
                ),
            ],
            size="sm",
        )
        return True, what, asked.model_dump(mode="json")

    @app.callback(
        Output(_MODAL_ID, "opened", allow_duplicate=True),
        Input(_CANCEL_ID, "n_clicks"),
        prevent_initial_call=True,
    )
    def cancel(clicks: int | None) -> bool:
        if not clicks:
            raise PreventUpdate
        return False

    @app.callback(
        Output(_MODAL_ID, "opened", allow_duplicate=True),
        Output(LEFTOVERS_CONTENT_ID, "children", allow_duplicate=True),
        Input(_CONFIRM_ID, "n_clicks"),
        State(_PENDING_ID, "data"),
        prevent_initial_call=True,
        running=busy_while_running(_CONFIRM_ID),
    )
    def confirm(clicks: int | None, pending: dict[str, Any] | None) -> tuple[bool, Component]:
        if not clicks or pending is None:
            raise PreventUpdate
        asked = _DeleteButton.model_validate(pending)
        app_, store, tasks = current_dash_app(), get_data_store(), get_task_store()
        try:
            dropped = drop_leftover(app_, store, tasks, asked.kind, asked.name)
        except PermissionError as refused:
            return False, dmc.Alert(str(refused), title="Not deleted", color="red", variant="light")
        done = f"Deleted {dropped:,} of {_label(asked.kind).lower()} {asked.name}."
        return False, _render(leftovers(app_, store, tasks), done=done)
