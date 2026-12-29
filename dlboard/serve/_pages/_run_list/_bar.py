"""
The header row over a run list, which becomes the bar of actions on its selected rows, and the browser half of every request to the list.

With nothing selected, the row over a list is its name and what applies to the whole list: its Pins menu, its columns, and
the eye over its eyes, which draws or hides every run listed. Once a row is selected, the bar takes that row's place
(`selection_bar.js`), as a mail client's does: how many are selected and a way to clear them, then a menu each to compare,
pin and tag, and the rarer actions (keeping, removing, deleting) behind a "more" menu at its end, the destructive one last.
The bar takes no room of its own, and the list never moves as a selection comes and goes. A single run is acted on from its
row's own menu (`row_menu_column_def`).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, cast

import dash_mantine_components as dmc
from dash import Input, Output, State, html

from dlboard.serve import ClientsideScript, Icon, get_data_store, hint_attributes, icon
from dlboard.serve._pages._dash_helpers import TriggeredId, require_triggered_id
from dlboard.serve._pages._run_list import _ids

if TYPE_CHECKING:
    from collections.abc import Sequence

    from dash import Dash
    from dash.development.base_component import Component

    from dlboard.models import ProjectId
    from dlboard.serve._pages._run_list._model import RunAction


TAG_PICKER_LIMIT: Final = 20
"""The most tags the bar's tag box offers at once: the first of the project's, or the ones what is typed finds."""


class _TagPickerId(TriggeredId):
    project_id: ProjectId


_ACTION_GATE_JS = ClientsideScript(Path(__file__).with_name("action_gate.js"))
_CELL_GATE_JS = ClientsideScript(Path(__file__).with_name("cell_gate.js"))
_CLICK_GATE_JS = ClientsideScript(Path(__file__).with_name("click_gate.js"))
_SELECTION_BAR_JS = ClientsideScript(Path(__file__).with_name("selection_bar.js"))
_CLEAR_SELECTION_JS = ClientsideScript(Path(__file__).with_name("clear_selection.js"))


def _labelled(label: str) -> dict[str, Any]:
    """An icon-only control's accessible name, and the hint that says it."""
    return cast("dict[str, Any]", {"aria-label": label, **hint_attributes(label)})


def run_list_header(title: Sequence[Component], *parts: Component | None) -> html.Div:
    """
    The row over a run list: its `title`, and `parts` at its far end (its Pins menu, its tools, its `action_bar`).

    A part marked `dl-run-list-notice` takes a line of its own beneath the row, and one marked `dl-run-list-slot` (a list's
    part that is drawn again on its own) lays its children out as the row's own. The bar is drawn over the row while a row of
    the list is selected.
    """
    return html.Div(
        [
            dmc.Group(list(title), gap="xs", wrap="nowrap", className="dl-run-list-title"),
            *(part for part in parts if part is not None),
        ],
        className="dl-run-list-header",
    )


def action_bar(surface: _ids.RunListSurface, *actions: Component, more: Sequence[Component]) -> html.Div:
    """
    The bar of actions on the rows selected in `surface`'s list: a Clear and how many, `actions`, and a menu of the rarer `more`.

    Part of the list's `run_list_header`, drawn as it is with nothing selected (hidden), which `selection_bar.js` corrects as
    soon as the grid says otherwise.
    """
    return html.Div(
        [
            dmc.ActionIcon(
                icon(Icon.CLOSE),
                id=_ids.clear_id(surface),
                n_clicks=0,
                variant="subtle",
                color="gray",
                size="sm",
                **_labelled("Clear selection"),
            ),
            dmc.Text(
                [
                    html.Span(id=_ids.count_id(surface)),
                    html.Span(" selected", className="dl-run-list-count-word"),
                ],
                size="xs",
                fw=600,
                className="dl-run-list-count",
            ),
            *actions,
            dmc.Menu(
                [
                    dmc.MenuTarget(
                        dmc.ActionIcon(
                            icon(Icon.MORE),
                            variant="subtle",
                            color="gray",
                            size="sm",
                            **_labelled("More actions"),
                        )
                    ),
                    dmc.MenuDropdown(list(more)),
                ],
                position="bottom-end",
                withinPortal=True,
            ),
        ],
        id=_ids.bar_id(surface),
        style={"display": "none"},
        className="dl-run-list-bar",
    )


def simple_action(
    surface: _ids.RunListSurface, action: RunAction, label: str, *, icon_name: Icon, color: str = "gray"
) -> Component:
    """A button of the bar that asks for `action` on the selected rows."""
    return dmc.Button(
        label,
        id=_ids.action_button(surface).of(action),
        n_clicks=0,
        variant="light",
        color=color,
        size="compact-xs",
        leftSection=icon(icon_name),
    )


def menu_action(
    surface: _ids.RunListSurface, action: RunAction, label: str, *, icon_name: Icon, color: str | None = None
) -> Component:
    """An item of one of the bar's menus that asks for `action` on the selected rows."""
    return dmc.MenuItem(
        label,
        id=_ids.action_button(surface).of(action),
        n_clicks=0,
        color=color,
        leftSection=icon(icon_name),
    )


def menu_button(label: str) -> Component:
    """The button that opens one of the bar's menus: its name, and a chevron to say it opens something."""
    return dmc.Button(
        label,
        variant="light",
        color="gray",
        size="compact-xs",
        rightSection=icon(Icon.CHEVRON_DOWN),
    )


def register_run_list(app: Dash, surface: _ids.RunListSurface, grid_id: str) -> None:
    """
    The browser's half of a run list on `surface`, drawn as the grid `grid_id`.

    The bar follows the selection, and what is clicked (a button of the bar, or a row's eye) is written to the surface's
    request store.

    The page's callback listens to that store, which is in its layout from the start, and not to the buttons and the grid, which
    mount with the list and would call it as they do.
    """
    app.clientside_callback(
        _SELECTION_BAR_JS.source,
        Output(_ids.bar_id(surface), "style"),
        Output(_ids.count_id(surface), "children"),
        Input(grid_id, "selectedRows", allow_optional=True),
    )
    app.clientside_callback(
        _CLEAR_SELECTION_JS.source,
        Output(_ids.clear_id(surface), "style"),
        Input(_ids.clear_id(surface), "n_clicks", allow_optional=True),
        State(grid_id, "id", allow_optional=True),
        prevent_initial_call=True,
    )
    app.clientside_callback(
        _ACTION_GATE_JS.source,
        Output(_ids.request_store_id(surface), "data"),
        Input(_ids.action_button(surface).all(), "n_clicks", allow_optional=True),
        State(grid_id, "selectedRows", allow_optional=True),
        State(_ids.tag_picker(surface).all(), "value", allow_optional=True),
        prevent_initial_call=True,
    )

    @app.callback(
        Output(_ids.tag_picker(surface).match(), "data"),
        Input(_ids.tag_picker(surface).match(), "value"),
        prevent_initial_call=True,
    )
    def search_tags(typed: str | None) -> list[str]:
        """The project's tags that what is typed in the tag box finds, a page of them: every tag is a search away."""
        project_id = require_triggered_id(_TagPickerId).project_id
        return get_data_store().search_tags(project_id, search=typed or "", limit=TAG_PICKER_LIMIT)

    app.clientside_callback(
        _CELL_GATE_JS.source,
        Output(_ids.request_store_id(surface), "data", allow_duplicate=True),
        Input(grid_id, "cellRendererData", allow_optional=True),
        prevent_initial_call=True,
    )


def register_click_gate(app: Dash, button: str, store: str) -> None:
    """
    Write when `button` was clicked to the store `store`, for a server callback to listen to instead of the button.

    Dash calls a server callback listening to a button as the page draws it, though nobody clicked, when the callback also
    writes something the page waits on: this one is the browser's own, and writes only on a click.
    """
    app.clientside_callback(
        _CLICK_GATE_JS.source,
        Output(store, "data"),
        Input(button, "n_clicks", allow_optional=True),
        prevent_initial_call=True,
    )
