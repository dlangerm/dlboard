"""
Shared "delete with confirmation" button + modal.

Reused wherever a soft-deletable entity needs a delete affordance (project, experiment). Mirrors
`_description_editor.py`'s button-opens-modal shape.
"""

from __future__ import annotations

import typing
from typing import TYPE_CHECKING, Any

import dash_mantine_components as dmc
from dash import Input, Output, State
from dash.exceptions import PreventUpdate

from dlboard.serve import Icon
from dlboard.serve import _constants as constants
from dlboard.serve._component_ids import ButtonId, ModalId
from dlboard.serve._pages._dash_helpers import dialog_buttons, register_open_on_click, tooltipped_action_icon

if TYPE_CHECKING:
    from collections.abc import Callable

    from dash import Dash
    from dash.development.base_component import Component


class DeleteConfirmIds[P](typing.NamedTuple):
    """Component ids for one delete-with-confirmation control."""

    button: ButtonId[P]
    modal: ModalId[P]
    confirm: ButtonId[P]
    cancel: ButtonId[P]

    @classmethod
    def of(cls, noun: str) -> DeleteConfirmIds[P]:
        """The ids of the control that deletes a page's `noun`."""
        return cls(
            button=ButtonId(f"delete-{noun}-button"),
            modal=ModalId(f"delete-{noun}-modal"),
            confirm=ButtonId(f"delete-{noun}-confirm"),
            cancel=ButtonId(f"delete-{noun}-cancel"),
        )


def delete_confirm_modal(
    ids: DeleteConfirmIds[Any], *, entity_noun: str, body: str | None = None
) -> dmc.Modal:
    """
    The confirmation modal on its own, for a trigger that isn't a plain button (e.g. a menu item).

    `body` defaults to the soft-delete wording; pass one for an entity that's deleted for good.
    """
    return dmc.Modal(
        id=ids.modal,
        title=f"Delete this {entity_noun}?",
        opened=False,
        children=[
            dmc.Text(
                body
                or f"This soft-deletes the {entity_noun} and everything under it. It can be "
                "restored from the admin Trash until it's permanently purged."
            ),
            dialog_buttons(ids.cancel, dmc.Button("Delete", id=ids.confirm, color="red"), mt="sm"),
        ],
    )


def render_delete_control(
    ids: DeleteConfirmIds[Any], *, label: str, entity_noun: str, icon_only: bool = False
) -> list[Component]:
    """A delete button (or, with `icon_only`, a tooltipped trash icon) plus its confirmation modal."""
    trigger = (
        tooltipped_action_icon(Icon.DELETE, component_id=ids.button, label=label, color="red")
        if icon_only
        else dmc.Button(label, id=ids.button, n_clicks=0, color="red", variant="light", size="xs")
    )
    return [trigger, delete_confirm_modal(ids, entity_noun=entity_noun)]


def register_delete_callbacks[I: int](
    app: Dash,
    ids: DeleteConfirmIds[Any],
    entity_id_state: State,
    *,
    on_confirm: Callable[[I], str],
) -> None:
    """
    Wire up open/confirm/cancel for one delete control that navigates away after deleting.

    `on_confirm` performs the actual soft-delete given the resolved entity id and returns the href
    to navigate to afterwards (e.g. back to the project list after deleting a project, or back to
    the owning project after deleting an experiment) -- a single callable rather than a separate
    delete/redirect pair, since building the redirect target (e.g. an experiment's `project_id`)
    often needs data only available *before* the delete happens.

    Navigation is a hard reload (`Location.refresh=True`), not a soft `use_pages` navigation --
    matches `_experiment/__init__.py`'s experiment-delete flow, and reliably lands on the target page
    instead of depending on `dcc.Location`'s client-side pathname routing picking up a bare `href`
    update.
    """
    register_open_on_click(app, ids.modal, ids.button)
    register_open_on_click(app, ids.modal, ids.cancel, opened=False)

    @app.callback(
        Output(constants.LOCATION_ID, "href", allow_duplicate=True),
        Output(constants.LOCATION_ID, "refresh", allow_duplicate=True),
        Output(ids.modal, "opened", allow_duplicate=True),
        Input(ids.confirm, "n_clicks"),
        entity_id_state,
        prevent_initial_call=True,
    )
    def confirm_delete(n_clicks: int, entity_id: I | None) -> tuple[str, bool, bool]:
        if not n_clicks or entity_id is None:
            raise PreventUpdate
        return on_confirm(entity_id), True, False
