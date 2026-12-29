"""
Starting a comparison from the project page's Comparisons tab: name it, and it opens with nothing in it yet.

The other ways to start one begin with runs (`_experiment/_compare.py`). This one has none to begin with, so the page it
opens asks for them: a comparison with no runs opens with its Add runs modal up (`serve/_pages/comparison.py`).
"""

from __future__ import annotations

import typing
from typing import TYPE_CHECKING, Any

import dash_mantine_components as dmc
from dash import Dash, Input, NoUpdate, Output, State, no_update
from dash.dcc import Store
from dash.exceptions import PreventUpdate

from dlboard.serve import Icon, get_data_store, icon
from dlboard.serve import _constants as constants
from dlboard.serve._component_ids import ButtonId, StoreId, ValueId
from dlboard.serve._pages._dash_helpers import busy_while_running, register_navigate
from dlboard.serve._pages._experiment._compare import start_comparison
from dlboard.serve._url import relative_path

if TYPE_CHECKING:
    from dash.development.base_component import Component

    from dlboard.models import ProjectId
    from dlboard.serve._pages._comparison import _ids as ids

NEW_NAME_ID: ValueId[ids.ComparisonPage] = ValueId("new-comparison-name")
NEW_BUTTON_ID: ButtonId[ids.ComparisonPage] = ButtonId("new-comparison-button")
NEW_DESTINATION_ID: StoreId[ids.ComparisonPage] = StoreId("new-comparison-destination")
"""Where the comparison just started is, for the browser to go to (`register_navigate`)."""


def new_comparison_form() -> Component:
    """The name of a new comparison and the button that starts it, over the project page's list of them."""
    return dmc.Group(
        [
            dmc.TextInput(
                id=NEW_NAME_ID,
                placeholder="New comparison name",
                w=240,
                **typing.cast("dict[str, Any]", {"aria-label": "New comparison name"}),
            ),
            dmc.Button("New comparison", id=NEW_BUTTON_ID, leftSection=icon(Icon.ADD), variant="light"),
            Store(id=NEW_DESTINATION_ID),
        ],
        gap="xs",
        align="flex-start",
        mb="md",
    )


def register_new_comparison(app: Dash) -> None:
    """Start the comparison the form names, and go to it."""
    register_navigate(app, NEW_DESTINATION_ID)

    @app.callback(
        Output(NEW_DESTINATION_ID, "data"),
        Output(NEW_NAME_ID, "error"),
        Input(NEW_BUTTON_ID, "n_clicks"),
        Input(NEW_NAME_ID, "n_submit"),
        State(constants.STATE_PROJECT_ID, "data"),
        State(NEW_NAME_ID, "value"),
        prevent_initial_call=True,
        running=busy_while_running(NEW_BUTTON_ID),
    )
    def start(
        n_clicks: int | None, n_submit: int | None, project_id: ProjectId, name: str | None
    ) -> tuple[str | NoUpdate, str | None]:
        if not n_clicks and not n_submit:
            raise PreventUpdate
        if not name or not name.strip():
            return no_update, "Give the comparison a name"
        started = start_comparison(get_data_store(), project_id, name.strip(), frozenset(), layout=None)
        return relative_path(f"/comparison/{started.id}"), None
