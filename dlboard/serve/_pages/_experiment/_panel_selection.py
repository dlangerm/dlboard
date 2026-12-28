"""
Selecting several panels, to delete them or move them to a tab together.

Which are selected is the browser's alone (`panel_selection.js`): each panel's header carries a box to tick, which is a
plain element, so a page of panels pays nothing for it (see `_panel_actions.py`), and the selection outlives the redraws
that draw the boxes again. While there is one, a bar over the page says how many panels it holds and offers what can be
done with them. Each of the bar's buttons sends the selection to a store, as a `PanelsRequest`, which the feature that
does the rest listens to; dragging a selected panel's grip drags them all (`_experiment_page_dragdrop.js`).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, cast

import dash_mantine_components as dmc
from dash import Input, Output, html
from pydantic import BaseModel, Field

from dlboard.serve import AssetKind, ClientsideScript, Icon, hint_attributes, icon
from dlboard.serve._component_ids import DivId, StoreId
from dlboard.serve._pages._experiment._ids import STATE_PAGE_STORAGE, ExperimentPage

if TYPE_CHECKING:
    from dash import Dash

ASSETS: Final = [
    (AssetKind.SCRIPT, Path(__file__).with_name("panel_selection.js")),
    (AssetKind.STYLESHEET, Path(__file__).with_name("panel_selection.css")),
]
_KEEP_JS: Final = ClientsideScript(Path(__file__).with_name("panel_selection_keep.js"))

PANEL_SELECTION_BAR_ID: DivId[ExperimentPage] = DivId("panel-selection-bar")
PANEL_SELECTION_COUNT_ID: DivId[ExperimentPage] = DivId("panel-selection-count")
DELETE_PANELS_STORE_ID: StoreId[ExperimentPage] = StoreId("delete-panels-request")
"""Set to a `PanelsRequest`: the panels to ask about deleting."""
NEW_TAB_PANELS_STORE_ID: StoreId[ExperimentPage] = StoreId("new-tab-panels-request")
"""Set to a `PanelsRequest`: the panels a new tab is wanted for, from the bar or dropped on the New tab button."""


class PanelsRequest(BaseModel, frozen=True, extra="forbid"):
    """Panels that something is asked of together, by name."""

    panels: list[str] = Field(min_length=1)


def panel_select_box(panel_name: str) -> html.Button:
    """The box in a panel's header that selects it."""
    return html.Button(
        className="dl-panel-select",
        type="button",
        role="checkbox",
        **cast(
            "dict[str, Any]",
            {
                "aria-checked": "false",
                "aria-label": f"Select {panel_name}",
                "data-panel-name": panel_name,
                **hint_attributes("Select, to move or delete several panels together"),
            },
        ),
    )


def _action(label: str, glyph: Icon, store: StoreId[ExperimentPage], *, color: str) -> dmc.Button:
    """A button of the bar: a click sends the selected panels to `store`."""
    return dmc.Button(
        label,
        leftSection=icon(glyph),
        size="compact-sm",
        variant="light",
        color=color,
        **cast("dict[str, Any]", {"data-dl-panels-to": store}),
    )


def panel_selection_bar() -> html.Div:
    """The bar of what can be done with the selected panels, for the page to render once: hidden while there are none."""
    return html.Div(
        [
            html.Span(id=PANEL_SELECTION_COUNT_ID, className="dl-panel-selection-count"),
            _action("Move to new tab…", Icon.ADD, NEW_TAB_PANELS_STORE_ID, color="gray"),
            _action("Delete…", Icon.DELETE, DELETE_PANELS_STORE_ID, color="red"),
            dmc.ActionIcon(
                icon(Icon.CLOSE),
                variant="subtle",
                color="gray",
                size="sm",
                **cast(
                    "dict[str, Any]",
                    {
                        "data-dl-panels-clear": "",
                        "aria-label": "Clear the selection",
                        **hint_attributes("Clear the selection"),
                    },
                ),
            ),
        ],
        id=PANEL_SELECTION_BAR_ID,
        className="dl-panel-selection",
        hidden=True,
    )


def register_panel_selection(app: Dash) -> None:
    """Drop from the selection what an edit took off the page."""
    app.clientside_callback(
        _KEEP_JS.source,
        Output(PANEL_SELECTION_BAR_ID, "id"),  # never written: the script answers `no_update`
        Input(STATE_PAGE_STORAGE, "data"),
    )
