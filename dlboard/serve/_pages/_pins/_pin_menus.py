"""The Pin menu of a run list's bar: the colours to pin the selected runs in, and the ones to unpin them from, as pins."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import dash_mantine_components as dmc

from dlboard.models import PinColor
from dlboard.serve._pages._pins._pin_view import pin_glyph
from dlboard.serve._pages._run_list import RunAction, RunListSurface, menu_button
from dlboard.serve._pages._run_list._ids import action_button

if TYPE_CHECKING:
    from dash.development.base_component import Component

_COLUMNS = 5
"""How many colours a row of the menu holds: ten colours are two rows of five."""


def _unpin_item_style(color: PinColor) -> dict[str, str]:
    """An Unpin item is shown while the page says the viewer holds `color` on a selected run (`unpin_colors.js`), else hidden."""
    return {"display": f"var(--dl-unpin-{color.value}, none)"}


def _colors(surface: RunListSurface, action: RunAction, label: str) -> Component:
    """The colours to `action` the selected runs in: each a pin in its colour, named only to a screen reader."""
    unpinning = action is RunAction.UNPIN
    return dmc.SimpleGrid(
        [
            dmc.MenuItem(
                pin_glyph(color),
                id=action_button(surface).of(action, color=color),
                p=6,
                style=_unpin_item_style(color) if unpinning else None,
                **cast("dict[str, Any]", {"aria-label": f"{label} {color.value}"}),
            )
            for color in PinColor
        ],
        cols=_COLUMNS,
        spacing=2,
    )


def pin_menu(surface: RunListSurface) -> Component:
    """The Pin menu of `surface`'s bar: a colour to pin the selected runs in, or one of yours on them to take back."""
    return dmc.Menu(
        [
            dmc.MenuTarget(menu_button("Pin")),
            dmc.MenuDropdown(
                [
                    dmc.MenuLabel("Pin in"),
                    _colors(surface, RunAction.PIN, "Pin"),
                    dmc.MenuDivider(),
                    dmc.MenuLabel("Unpin"),
                    _colors(surface, RunAction.UNPIN, "Unpin"),
                    dmc.Text(
                        "You hold no pin on these",
                        size="xs",
                        c="dimmed",
                        p=6,
                        style={"display": "var(--dl-unpin-none, none)"},
                    ),
                ]
            ),
        ],
        position="bottom-start",
        withinPortal=True,
    )
