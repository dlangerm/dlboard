"""
A panel's actions menu: suggest, rename, chart settings, select its charts, delete, and the panel's own sync and layout.

The menu is built in the browser (`panel_actions.js`) when a panel's button is clicked, never sent as Dash components:
every component on a page costs each update of it, and a menu of ~15 for each panel on a page made a redraw of the page's
charts seconds slower, with the menus all closed. What the menu holds is described here, once a page (`PanelMenu`, on
`panel_menu()`), and each panel's button carries only its own settings (`PanelActions`). Picking a command sets that
command's store (`PANEL_COMMAND`) to the panel it is of; changing a setting sets `PANEL_EDIT_STORE_ID` to the panel's
settings as they now are.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Any, ClassVar, Final, cast

import dash_mantine_components as dmc
from dash import dcc, html
from pydantic import BaseModel

from dlboard import models
from dlboard.serve import AssetKind, Icon, icon
from dlboard.serve._component_ids import PatternId, StoreId
from dlboard.serve._pages._experiment._ids import ExperimentPage

ASSETS: Final = [
    (AssetKind.SCRIPT, Path(__file__).with_name("panel_actions.js")),
    (AssetKind.STYLESHEET, Path(__file__).with_name("panel_actions.css")),
]


class PanelCommand(StrEnum):
    """What a panel's actions menu asks of the page, other than a change to the panel's settings."""

    SUGGEST = "suggest"
    RENAME = "rename"
    CHART_SETTINGS = "chart-settings"
    SELECT_CHARTS = "select-charts"
    BULK_DELETE = "bulk-delete"
    DELETE = "delete"


class PanelCommandPattern(PatternId[ExperimentPage]):
    """A store per `PanelCommand`, set to a `PanelCommandRequest` when the command is picked."""

    KEYS: ClassVar[tuple[str, ...]] = ("command",)

    def of(self, command: PanelCommand) -> dict[str, str]:
        return {"type": self.type, "command": command}


PANEL_COMMAND: Final = PanelCommandPattern("panel-command")
PANEL_EDIT_STORE_ID: StoreId[ExperimentPage] = StoreId("panel-edit-request")
"""Set to a `PanelActions`: a panel's settings, as its menu changed them."""


class PanelCommandRequest(BaseModel, frozen=True, extra="forbid"):
    """A command picked from a panel's actions menu: which panel it is of (its store says which command)."""

    panel: str


class PanelSettings(BaseModel, frozen=True, extra="forbid"):
    """A panel's settings, as its actions menu shows and changes them."""

    sync: bool
    layout: models.PanelLayout
    grid_columns: models.GridColumns

    @classmethod
    def of(cls, panel: models.PanelInstance[Any, Any]) -> PanelSettings:
        return cls(sync=panel.sync, layout=panel.layout, grid_columns=panel.grid_columns)


class PanelActions(BaseModel, frozen=True, extra="forbid"):
    """What a panel's actions button carries for its menu: the panel, and its settings."""

    panel: str
    settings: PanelSettings


class PanelMenuItem(BaseModel, frozen=True, extra="forbid"):
    """A command in every panel's actions menu."""

    command: PanelCommand
    label: str
    icon: str
    """Its icon's class (`Icon.class_name`)."""
    danger: bool = False


class PanelMenuGroup(BaseModel, frozen=True, extra="forbid"):
    """Commands drawn together, between dividers, under a heading if they have one."""

    heading: str | None = None
    items: list[PanelMenuItem]


class PanelMenu(BaseModel, frozen=True, extra="forbid"):
    """Every panel's actions menu, but for the panel itself: its commands a group at a time, and how its settings read."""

    groups: list[PanelMenuGroup]
    """The settings come before the last group."""
    sync_label: str
    layouts: dict[models.PanelLayout, str]
    columns_label: str
    min_columns: int
    max_columns: int
    step_icon: str
    """The icon of the buttons that step the column count down, and turned over, up (`Icon.class_name`)."""


def _item(command: PanelCommand, label: str, glyph: Icon, *, danger: bool = False) -> PanelMenuItem:
    return PanelMenuItem(command=command, label=label, icon=glyph.class_name, danger=danger)


PANEL_MENU: Final = PanelMenu(
    groups=[
        PanelMenuGroup(
            items=[
                _item(PanelCommand.SUGGEST, "Suggest charts", Icon.SUGGEST),
                _item(PanelCommand.RENAME, "Rename panel…", Icon.EDIT),
                _item(PanelCommand.CHART_SETTINGS, "Chart settings…", Icon.ADMIN),
                _item(PanelCommand.SELECT_CHARTS, "Select all charts", Icon.COPIED),
            ]
        ),
        PanelMenuGroup(
            heading="Charts matching the chart filter",
            items=[_item(PanelCommand.BULK_DELETE, "Delete…", Icon.DELETE, danger=True)],
        ),
        PanelMenuGroup(items=[_item(PanelCommand.DELETE, "Delete panel…", Icon.DELETE, danger=True)]),
    ],
    sync_label="Sync crosshair and step across charts",
    layouts={"fill": "Fill", "packed": "Packed", "grid": "Grid"},
    columns_label="Grid columns",
    min_columns=models.MIN_GRID_COLUMNS,
    max_columns=models.MAX_GRID_COLUMNS,
    step_icon=Icon.CHEVRON_DOWN.class_name,
)


def panel_menu() -> list[html.Div | dcc.Store]:
    """What every panel's menu needs on the page, once: its description, and the stores its choices are sent to."""
    return [
        html.Div(hidden=True, **cast("dict[str, Any]", {"data-dl-panel-menu": PANEL_MENU.model_dump_json()})),
        dcc.Store(id=PANEL_EDIT_STORE_ID),
        *(dcc.Store(id=PANEL_COMMAND.of(command)) for command in PanelCommand),
    ]


def panel_actions_button(
    panel: models.PanelInstance[Any, Any], component_id: dict[str, str]
) -> dmc.ActionIcon:
    """The button that opens `panel`'s actions menu."""
    actions = PanelActions(panel=panel.name, settings=PanelSettings.of(panel))
    return dmc.ActionIcon(
        # Not the three dots: next to the drag handle's grip (also dots) that read as one more handle, not as a menu.
        icon(Icon.OPTIONS),
        variant="subtle",
        size="sm",
        color="gray",
        id=component_id,
        **cast(
            "dict[str, Any]",
            {
                "aria-label": "Panel actions",
                "aria-haspopup": "menu",
                "data-dl-panel-actions": actions.model_dump_json(),
            },
        ),
    )
