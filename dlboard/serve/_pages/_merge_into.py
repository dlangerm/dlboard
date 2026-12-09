"""
Shared "merge into another" button + modal: move everything of a project or experiment into another of its kind.

Mirrors `_delete_confirm.py`'s button-opens-modal shape. Which targets are offered is the caller's to say: the project
page offers the projects its viewer owns, the experiment page its project's other experiments.
"""

from __future__ import annotations

import typing
from typing import TYPE_CHECKING, Any

import dash_mantine_components as dmc
from dash import Input, Output, State, no_update
from dash.exceptions import PreventUpdate

from dlboard import models
from dlboard.serve import Icon
from dlboard.serve import _constants as constants
from dlboard.serve._pages._dash_helpers import tooltipped_action_icon
from dlboard.serve._pages._delete_confirm import register_modal_toggle

if TYPE_CHECKING:
    from collections.abc import Callable

    from dash import Dash
    from dash.development.base_component import Component


class MergeIds(typing.NamedTuple):
    """Component ids for one merge-into control."""

    button: str
    modal: str
    target: str
    error: str
    confirm: str
    cancel: str


def render_merge_control(
    ids: MergeIds, *, entity_noun: str, targets: list[dict[str, str]], body: str
) -> list[Component]:
    """A tooltipped merge icon, plus its modal: `body` says what a merge does, `targets` are the `Select`'s options."""
    return [
        tooltipped_action_icon(
            Icon.MERGE, component_id=ids.button, label=f"Merge into another {entity_noun}"
        ),
        dmc.Modal(
            id=ids.modal,
            title=f"Merge this {entity_noun} into another?",
            opened=False,
            children=[
                dmc.Text(body, size="sm"),
                dmc.Select(
                    id=ids.target,
                    data=targets,
                    placeholder=f"The {entity_noun} to merge into",
                    nothingFoundMessage=f"No {entity_noun} to merge into",
                    searchable=True,
                    mt="sm",
                    **typing.cast("dict[str, Any]", {"aria-label": f"The {entity_noun} to merge into"}),
                ),
                dmc.Text(id=ids.error, c="red", size="sm", mt="xs"),
                dmc.Group(
                    [
                        dmc.Button("Cancel", id=ids.cancel, variant="default"),
                        dmc.Button("Merge", id=ids.confirm, color="red"),
                    ],
                    justify="flex-end",
                    mt="sm",
                ),
            ],
        ),
    ]


def register_merge_callbacks(
    app: Dash, ids: MergeIds, entity_id_state: State, *, on_confirm: Callable[[int, int], str]
) -> None:
    """
    Wire up open/confirm/cancel for one merge control, which navigates to the target after merging.

    `on_confirm` merges the entity (its id first) into the target picked, and returns the target's href. A merge the store
    refuses (`MergeRefusedError`: a run still running, say) leaves the modal open, saying why.
    """
    register_modal_toggle(app, ids.modal, opener=ids.button, closer=ids.cancel)

    @app.callback(
        Output(constants.LOCATION_ID, "href", allow_duplicate=True),
        Output(constants.LOCATION_ID, "refresh", allow_duplicate=True),
        Output(ids.modal, "opened", allow_duplicate=True),
        Output(ids.error, "children"),
        Input(ids.confirm, "n_clicks"),
        State(ids.target, "value"),
        entity_id_state,
        prevent_initial_call=True,
    )
    def confirm_merge(n_clicks: int | None, target: str | None, entity_id: int | None) -> tuple[Any, ...]:
        if not n_clicks or entity_id is None:
            raise PreventUpdate
        if not target:
            return no_update, no_update, no_update, "Pick one to merge into."
        try:
            href = on_confirm(entity_id, int(target))
        except models.MergeRefusedError as refused:
            return no_update, no_update, no_update, str(refused)
        return href, True, False, ""
