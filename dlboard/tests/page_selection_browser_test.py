"""Selecting several panels of a page, or several charts, and moving or deleting them together."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from dlboard import models
from dlboard.client._rest_api import BasicDlboardAPI
from dlboard.conftest import experiment_on, logged_steps
from dlboard.serve._pages._experiment._page_selection import CHART_SELECTION_BAR_ID, PANEL_SELECTION_BAR_ID
from dlboard.serve._pages._experiment._panel_view import NEW_TAB_BUTTON_ID, PANEL_FILTER_ID
from dlboard.tests.browser_test import (
    _create_panel,
    _current_page_model,
    _panel_chart_columns,
    new_experiment,
    open_new_experiment,
    open_with_charts,
)

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page

pytestmark = pytest.mark.browser


def _header(page: Page, panel: str) -> Locator:
    return page.locator(".dl-panel-item-header").filter(
        has=page.get_by_role("button", name=panel, exact=True)
    )


def _select(page: Page, *panels: str) -> None:
    for panel in panels:
        _header(page, panel).hover()
        page.get_by_role("checkbox", name=f"Select {panel}", exact=True).click()


def _tabs(page: Page) -> dict[str, str]:
    """The tab each panel is on, in the order the panels are in."""
    experiment_id = experiment_on(page)
    return {panel.name: panel.tab for panel in _current_page_model(page, experiment_id).panels}


def test_selected_panels_move_to_tabs_and_are_deleted_together(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    open_new_experiment(page, live_server_url, "Panel Selection Experiment")
    for panel in ("a", "b", "c", "d"):
        _create_panel(page, panel)
        expect(_header(page, panel)).to_be_visible()
    bar = page.locator(f"#{PANEL_SELECTION_BAR_ID}")
    expect(bar).to_be_hidden()

    # Dropped on the New tab button, both are picked for the tab it asks the name of.
    _select(page, "a", "c")
    expect(bar).to_contain_text("2 panels selected")
    _header(page, "c").locator(".dl-panel-drag-handle").drag_to(page.locator(f"#{NEW_TAB_BUTTON_ID}"))
    dialog = page.get_by_role("dialog", name="New tab")
    dialog.get_by_role("textbox").first.fill("Moved")
    dialog.get_by_role("button", name="Create", exact=True).click()
    expect(page.get_by_role("tab", name="Moved")).to_be_visible()
    expect(_header(page, "a")).to_be_visible()
    assert _tabs(page) == {"a": "Moved", "b": "", "c": "Moved", "d": ""}

    # They are still selected where they went, so another can join them from another tab, and all go back to it together.
    expect(page.get_by_role("checkbox", name="Select a", exact=True)).to_be_checked()
    page.get_by_role("tab", name="General").click()
    _select(page, "d")
    expect(bar).to_contain_text("3 panels selected")
    _header(page, "d").locator(".dl-panel-drag-handle").drag_to(
        _header(page, "b"), target_position={"x": 100, "y": 3}
    )
    expect(page.get_by_role("tab")).to_have_count(0)
    assert list(_tabs(page).items()) == [("a", ""), ("c", ""), ("d", ""), ("b", "")]

    # Deleted together, once the page has said which.
    page.get_by_role("checkbox", name="Select d", exact=True).click()
    bar.get_by_role("button", name="Delete…").click()
    question = page.get_by_role("dialog", name="Delete 2 panels?")
    expect(question).to_contain_text("This deletes a, c, and the 0 charts in them.")
    question.get_by_role("button", name="Delete", exact=True).click()
    expect(_header(page, "a")).to_have_count(0)
    expect(bar).to_be_hidden()
    assert list(_tabs(page)) == ["d", "b"]

    assert console_errors == []


def test_select_all_takes_the_panels_of_the_tab_that_its_filter_matches(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    open_new_experiment(page, live_server_url, "Select All Panels Experiment")
    for panel in ("loss a", "loss b", "lr"):
        _create_panel(page, panel)
        expect(_header(page, panel)).to_be_visible()
    bar = page.locator(f"#{PANEL_SELECTION_BAR_ID}")
    every = page.get_by_role("checkbox", name="Select all panels", exact=True)

    page.locator(f"#{PANEL_FILTER_ID}").fill("loss")
    expect(_header(page, "lr")).to_have_count(0)
    every.click()
    expect(bar).to_contain_text("2 panels selected")
    expect(every).to_be_checked()

    # Moved to a tab of their own, they are all of it, and none of the one they left.
    bar.get_by_role("button", name="Move to new tab…").click()
    dialog = page.get_by_role("dialog", name="New tab")
    dialog.get_by_role("textbox").first.fill("Losses")
    dialog.get_by_role("button", name="Create", exact=True).click()
    expect(page.get_by_role("tab", name="Losses")).to_be_visible()
    expect(every).to_be_checked()
    page.locator(f"#{PANEL_FILTER_ID}").fill("")
    page.get_by_role("tab", name="General").click()
    expect(_header(page, "lr")).to_be_visible()
    expect(every).not_to_be_checked()

    assert console_errors == []


def test_selected_charts_move_between_panels_and_are_deleted_together(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    experiment_id = new_experiment(live_server_url, "Chart Selection Experiment").id
    api = BasicDlboardAPI(live_server_url)
    run = api.create_run(models.NewRun(experiment_id=experiment_id))
    api.log_metric_batch(logged_steps(run, {f"g/{name}": 1.0 for name in "abcdefgh"}))
    page.set_viewport_size({"width": 1280, "height": 2000})
    open_with_charts(page, live_server_url, experiment_id)
    bar = page.locator(f"#{CHART_SELECTION_BAR_ID}")
    in_g = page.locator('.dl-panel-body[data-panel-name="g"] .dl-chart-item')
    in_new = page.locator('.dl-panel-body[data-panel-name="picked"] .dl-chart-item')
    expect(in_g).to_have_count(8)

    # Two of them, to a panel that is made for them.
    for index in (1, 3):
        in_g.nth(index).hover()
        in_g.nth(index).get_by_role("checkbox", name="Select chart").click()
    expect(bar).to_contain_text("2 charts selected")
    bar.get_by_role("button", name="Move to panel…").click()
    dialog = page.get_by_role("dialog", name="Move 2 charts")
    dialog.get_by_role("button", name="Move", exact=True).click()
    expect(dialog).to_contain_text("Pick a panel, or name a new one")
    dialog.get_by_role("textbox", name="Panel").fill("picked")
    dialog.get_by_role("button", name="Move", exact=True).click()
    expect(in_new).to_have_count(2)
    expect(in_g).to_have_count(6)
    assert _panel_chart_columns(page, experiment_id, "picked") == ["g/b", "g/d"]

    # Still selected there, so a drag of one takes both back, beside the chart it is dropped on.
    expect(in_new.first.get_by_role("checkbox", name="Select chart")).to_be_checked()
    in_new.first.locator(".dl-chart-drag-handle").drag_to(in_g.first, target_position={"x": 2, "y": 5})
    expect(in_g).to_have_count(8)
    assert _panel_chart_columns(page, experiment_id, "g")[:3] == ["g/b", "g/d", "g/a"]

    # All that a panel's filter matches are selected from its menu, and go once the page has said how many.
    bar.get_by_role("button", name="Clear the selection").click()
    for _again in range(2):
        page.get_by_role("button", name="Panel actions").first.click()
        page.get_by_role("menuitem", name="Select all charts").click()
        expect(bar).to_contain_text("8 charts selected")
        bar.get_by_role("button", name="Clear the selection").click()
        expect(bar).to_be_hidden()
    page.get_by_placeholder("Filter charts").fill("g/a")
    expect(in_g).to_have_count(1)
    page.get_by_role("button", name="Panel actions").first.click()
    page.get_by_role("menuitem", name="Select all charts").click()
    page.get_by_placeholder("Filter charts").fill("")
    expect(in_g).to_have_count(8)
    in_g.first.get_by_role("checkbox", name="Select chart").click()
    bar.get_by_role("button", name="Delete…").click()
    question = page.get_by_role("dialog", name="Delete 2 charts?")
    expect(question).to_contain_text("This deletes 2 in g.")
    question.get_by_role("button", name="Delete", exact=True).click()
    expect(in_g).to_have_count(6)
    expect(bar).to_be_hidden()
    assert _panel_chart_columns(page, experiment_id, "g") == ["g/d", "g/c", "g/e", "g/f", "g/g", "g/h"]

    assert console_errors == []
