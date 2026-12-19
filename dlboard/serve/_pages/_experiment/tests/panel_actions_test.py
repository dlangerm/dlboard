"""A panel's actions menu, `panel_actions.js`: what it asks of the page for each choice, in a page of one panel."""

from __future__ import annotations

import html
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from dlboard.conftest import dom_id
from dlboard.serve._pages._experiment import _panel_actions
from dlboard.serve._pages._experiment._panel_actions import (
    PANEL_COMMAND,
    PANEL_EDIT_STORE_ID,
    PANEL_MENU,
    PanelActions,
    PanelCommand,
    PanelSettings,
)
from dlboard.serve._pages._experiment._panel_view import PANEL_GRID

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_SCRIPT = Path(_panel_actions.__file__).with_name("panel_actions.js")
_PANEL = PanelActions(panel="train", settings=PanelSettings(sync=True, layout="grid", grid_columns=3))
_LABELS = {item.command: item.label for group in PANEL_MENU.groups for item in group.items}


def _page(script_page: ScriptPage, actions: PanelActions = _PANEL, button_style: str = "") -> None:
    """The page's menu description, the panel's button, and its grid, with a chart in it that follows its columns."""
    script_page.page.set_content(
        f"""<div hidden data-dl-panel-menu="{html.escape(PANEL_MENU.model_dump_json())}"></div>
<button aria-label="Panel actions" style="{button_style}"
  data-dl-panel-actions="{html.escape(actions.model_dump_json())}">menu</button>
<div id="{html.escape(dom_id(PANEL_GRID.of(actions.panel)))}">
  <div data-dl-follow-panel-columns><i></i><i></i><i></i><i></i></div></div>"""
    )
    script_page.load(_SCRIPT)
    script_page.page.get_by_role("button", name="Panel actions").click()


@pytest.mark.parametrize("command", list(PanelCommand))
def test_picking_a_command_asks_it_of_the_panel_and_closes_the_menu(
    script_page: ScriptPage, command: PanelCommand
) -> None:
    _page(script_page)

    script_page.page.get_by_role("menuitem", name=_LABELS[command]).click()

    assert script_page.set_props == [(PANEL_COMMAND.of(command), {"data": {"panel": "train"}})]
    assert script_page.page.get_by_role("menu").count() == 0


@pytest.mark.parametrize(
    ("choose", "settings_after"),
    [
        pytest.param("switch", PanelSettings(sync=False, layout="grid", grid_columns=3), id="sync-off"),
        pytest.param("packed", PanelSettings(sync=True, layout="packed", grid_columns=3), id="packed"),
        pytest.param("grid", None, id="the-layout-it-has"),
    ],
)
def test_a_change_of_sync_or_layout_asks_for_the_panels_settings_as_they_now_are(
    script_page: ScriptPage, choose: str, settings_after: PanelSettings | None
) -> None:
    _page(script_page)
    menu = script_page.page.get_by_role("menu")

    match choose:
        case "switch":
            menu.get_by_role("switch", name=PANEL_MENU.sync_label).click()
        case "packed" | "grid" as layout:
            menu.get_by_role("radio", name=PANEL_MENU.layouts[layout]).click()

    asked = None if settings_after is None else _PANEL.model_copy(update={"settings": settings_after})
    assert script_page.set_props == ([(PANEL_EDIT_STORE_ID, {"data": asked.model_dump()})] if asked else [])
    assert menu.count() == 0  # the page is drawn again, with the panel as it now is


@settings(max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(typed=st.text(alphabet="0123456789 .", max_size=3))
@example(typed="3")  # the count it has: nothing to change
@example(typed="1.")  # a whole number, however it is written
def test_a_column_count_typed_in_is_applied_and_asked_for_only_when_it_is_a_whole_number_in_range(
    script_page: ScriptPage, typed: str
) -> None:
    """Applied at once to the grid and the charts that follow it; anything else leaves both, and shows the count again."""
    script_page.reload()
    _page(script_page)
    field = script_page.page.get_by_role("textbox", name=PANEL_MENU.columns_label)

    field.fill(typed)
    field.blur()

    try:
        value: float | None = float(typed.strip() or "0")
    except ValueError:
        value = None
    count = (
        int(value)
        if value is not None
        and value.is_integer()
        and PANEL_MENU.min_columns <= value <= PANEL_MENU.max_columns
        else None
    )
    changed = count is not None and count != _PANEL.settings.grid_columns
    asked = _PANEL.model_copy(update={"settings": _PANEL.settings.model_copy(update={"grid_columns": count})})
    assert script_page.set_props == (
        [(PANEL_GRID.of("train"), {"cols": count}), (PANEL_EDIT_STORE_ID, {"data": asked.model_dump()})]
        if changed
        else []
    )
    follower = script_page.page.locator("[data-dl-follow-panel-columns]")
    assert follower.get_attribute("data-dl-columns") == (str(count) if changed else None)
    assert field.input_value() == (typed if count is not None else "3")


@pytest.mark.parametrize("start", [PANEL_MENU.min_columns, 3, PANEL_MENU.max_columns])
@pytest.mark.parametrize(
    ("way", "by"),
    [("More columns", 1), ("Fewer columns", -1), ("ArrowUp", 1), ("ArrowDown", -1)],
)
def test_the_column_count_steps_by_one_from_its_buttons_or_keys_within_its_range(
    script_page: ScriptPage, start: int, way: str, by: int
) -> None:
    """As a number field's controls: the buttons, or up and down in the field, which stays focused."""
    actions = _PANEL.model_copy(
        update={"settings": _PANEL.settings.model_copy(update={"grid_columns": start})}
    )
    _page(script_page, actions)
    field = script_page.page.get_by_role("textbox", name=PANEL_MENU.columns_label)

    if way.startswith("Arrow"):
        field.focus()
        script_page.page.keyboard.press(way)
    else:
        button = script_page.page.get_by_role("button", name=way)
        assert button.locator(f".{PANEL_MENU.step_icon}").count() == 1
        button.click()

    count = min(max(start + by, PANEL_MENU.min_columns), PANEL_MENU.max_columns)
    asked = actions.model_copy(
        update={"settings": actions.settings.model_copy(update={"grid_columns": count})}
    )
    assert field.input_value() == str(count)
    assert script_page.set_props == (
        [(PANEL_GRID.of("train"), {"cols": count}), (PANEL_EDIT_STORE_ID, {"data": asked.model_dump()})]
        if count != start
        else []
    )
    if way.startswith("Arrow"):
        assert field.evaluate("field => field === document.activeElement")


@pytest.mark.parametrize("way", ["escape", "outside", "button"])
def test_the_menu_closes_on_escape_a_click_outside_it_or_on_its_button_and_asks_nothing(
    script_page: ScriptPage, way: str
) -> None:
    _page(script_page)
    page = script_page.page
    assert page.get_by_role("menu").count() == 1

    match way:
        case "escape":
            page.keyboard.press("Escape")
        case "outside":
            page.mouse.click(1, 400)
        case "button":
            page.get_by_role("button", name="Panel actions").click()

    assert page.get_by_role("menu").count() == 0
    assert script_page.set_props == []


def test_the_menu_opens_inside_the_window_under_a_button_at_its_edge(script_page: ScriptPage) -> None:
    _page(script_page, button_style="position: fixed; right: 0; top: 0")

    box = script_page.page.get_by_role("menu").bounding_box()
    width = script_page.page.evaluate("innerWidth")

    assert box is not None
    assert box["x"] >= 0
    assert box["x"] + box["width"] <= width
