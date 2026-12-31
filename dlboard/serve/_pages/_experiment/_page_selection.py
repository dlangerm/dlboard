"""
Selecting several panels, or several charts, to delete them or move them together.

Which are selected is the browser's alone (`page_selection.js`): each panel's header and each chart's card carries a box
to tick, which is a plain element, so a page of them pays little for it (see `_panel_actions.py`), and the selection
outlives the redraws that draw the boxes again. Panels and charts are selected apart, each with a bar over the page while
there are any, which says how many it holds and offers what can be done with them. Each of a bar's buttons sends the
selection to a store, as a `PanelsRequest` or a `ChartsRequest`, which the feature that does the rest listens to; dragging
the grip of one that is selected drags them all (`_experiment_page_dragdrop.js`).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, cast

import dash_mantine_components as dmc
from dash import Input, Output, html
from pydantic import BaseModel, Field

from dlboard.serve import AssetKind, ClientsideScript, Icon, hint_attributes, icon
from dlboard.serve._component_ids import DivId, StoreId
from dlboard.serve._pages._experiment._ids import STATE_PAGE_STORAGE, ExperimentPage

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from dash import Dash

ASSETS: Final = [
    (AssetKind.SCRIPT, Path(__file__).with_name("page_selection.js")),
    (AssetKind.STYLESHEET, Path(__file__).with_name("page_selection.css")),
]
_KEEP_JS: Final = ClientsideScript(Path(__file__).with_name("page_selection_keep.js"))
_ADD_JS: Final = ClientsideScript(Path(__file__).with_name("page_selection_add.js"))

PANEL_SELECTION_BAR_ID: DivId[ExperimentPage] = DivId("panel-selection-bar")
CHART_SELECTION_BAR_ID: DivId[ExperimentPage] = DivId("chart-selection-bar")

DELETE_PANELS_STORE_ID: StoreId[ExperimentPage] = StoreId("delete-panels-request")
"""Set to a `PanelsRequest`: the panels to ask about deleting."""
NEW_TAB_PANELS_STORE_ID: StoreId[ExperimentPage] = StoreId("new-tab-panels-request")
"""Set to a `PanelsRequest`: the panels a new tab is wanted for, from the bar or dropped on the New tab button."""
DELETE_CHARTS_STORE_ID: StoreId[ExperimentPage] = StoreId("delete-charts-request")
"""Set to a `ChartsRequest`: the charts to ask about deleting."""
MOVE_CHARTS_STORE_ID: StoreId[ExperimentPage] = StoreId("move-charts-request")
"""Set to a `ChartsRequest`: the charts to ask which panel to move to."""
SELECT_CHARTS_STORE_ID: StoreId[ExperimentPage] = StoreId("select-charts-request")
"""Set to a `ChartsRequest`, by the server: charts for the browser to select, with those it has."""

REQUEST_STORE_IDS: Final = [
    DELETE_PANELS_STORE_ID,
    NEW_TAB_PANELS_STORE_ID,
    DELETE_CHARTS_STORE_ID,
    MOVE_CHARTS_STORE_ID,
    SELECT_CHARTS_STORE_ID,
]
"""Every store above, for the page to hold."""


class PanelsRequest(BaseModel, frozen=True, extra="forbid"):
    """Panels that something is asked of together, by name."""

    panels: list[str] = Field(min_length=1)


class ChartsRequest(BaseModel, frozen=True, extra="forbid"):
    """Charts that something is asked of together, by id."""

    charts: list[str] = Field(min_length=1)


def _select_box(class_name: str, label: str, hint: str, data: Mapping[str, str] | None = None) -> html.Button:
    """A box that selects something: drawn unticked, and ticked by the browser."""
    return html.Button(
        className=f"dl-select-box {class_name}",
        type="button",
        role="checkbox",
        **cast(
            "dict[str, Any]",
            {"aria-checked": "false", "aria-label": label, **(data or {}), **hint_attributes(hint)},
        ),
    )


def panel_select_box(panel_name: str) -> html.Button:
    """The box in a panel's header that selects it."""
    return _select_box(
        "dl-panel-select",
        f"Select {panel_name}",
        "Select, to move or delete several panels together",
        {"data-panel-name": panel_name},
    )


def chart_select_box() -> html.Button:
    """The box in a chart's card that selects it: the card says which chart it is."""
    return _select_box("dl-chart-select", "Select chart", "Select, to move or delete several charts together")


def select_all_panels_box() -> html.Button:
    """The toolbar's box that selects every panel of the tab shown, or deselects them once they all are."""
    return _select_box(
        "dl-panel-select-all",
        "Select all panels",
        "Select every panel on this tab, or those the filter matches",
    )


def selectable_panels(names: Sequence[str]) -> html.Div:
    """
    The panels `select_all_panels_box` selects, for the browser to read: those of every page of the tab, not just the one drawn.

    Beside the panels rather than on the box, since a filter or another tab draws them again and not the toolbar.
    """
    return html.Div(hidden=True, **cast("dict[str, Any]", {"data-dl-selectable-panels": json.dumps(names)}))


def _action(label: str, glyph: Icon, store: StoreId[ExperimentPage], *, color: str) -> dmc.Button:
    """A button of a bar: a click sends what is selected to `store`."""
    return dmc.Button(
        label,
        leftSection=icon(glyph),
        size="compact-sm",
        variant="light",
        color=color,
        **cast("dict[str, Any]", {"data-dl-selection-to": store}),
    )


def _bar(bar_id: DivId[ExperimentPage], *actions: dmc.Button) -> html.Div:
    """The bar of what can be done with what is selected of one kind: hidden while nothing is."""
    return html.Div(
        [
            html.Span(className="dl-selection-count"),
            *actions,
            dmc.ActionIcon(
                icon(Icon.CLOSE),
                variant="subtle",
                color="gray",
                size="sm",
                **cast(
                    "dict[str, Any]",
                    {
                        "data-dl-selection-clear": "",
                        "aria-label": "Clear the selection",
                        **hint_attributes("Clear the selection"),
                    },
                ),
            ),
        ],
        id=bar_id,
        className="dl-selection-bar",
        hidden=True,
    )


def selection_bars() -> html.Div:
    """The bars of the selected panels and of the selected charts, for the page to render once."""
    return html.Div(
        [
            _bar(
                CHART_SELECTION_BAR_ID,
                _action("Move to panel…", Icon.MOVE_TO, MOVE_CHARTS_STORE_ID, color="gray"),
                _action("Delete…", Icon.DELETE, DELETE_CHARTS_STORE_ID, color="red"),
            ),
            _bar(
                PANEL_SELECTION_BAR_ID,
                _action("Move to new tab…", Icon.ADD, NEW_TAB_PANELS_STORE_ID, color="gray"),
                _action("Delete…", Icon.DELETE, DELETE_PANELS_STORE_ID, color="red"),
            ),
        ],
        className="dl-selection-bars",
    )


def register_page_selection(app: Dash) -> None:
    """Select the charts the server says to, and drop from the selection what an edit took off the page."""
    app.clientside_callback(
        _KEEP_JS.source,
        Output(PANEL_SELECTION_BAR_ID, "id"),  # never written: the script answers `no_update`
        Input(STATE_PAGE_STORAGE, "data"),
    )
    app.clientside_callback(
        _ADD_JS.source,
        Output(CHART_SELECTION_BAR_ID, "id"),  # nor this
        Input(SELECT_CHARTS_STORE_ID, "data"),
        prevent_initial_call=True,
    )
