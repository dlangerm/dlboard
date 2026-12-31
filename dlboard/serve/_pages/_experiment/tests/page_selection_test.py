"""Which panels and charts are selected, in the page alone: `page_selection.js`, `page_selection_keep.js` and `page_selection_add.js`."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from dlboard.conftest import NO_UPDATE
from dlboard.models import ChartInstance, PanelInstance
from dlboard.serve._pages._experiment._page_model import BasicExperimentPage
from dlboard.serve._pages._experiment._page_selection import (
    _ADD_JS,
    _KEEP_JS,
    ASSETS,
    CHART_SELECTION_BAR_ID,
    DELETE_CHARTS_STORE_ID,
    DELETE_PANELS_STORE_ID,
    PANEL_SELECTION_BAR_ID,
    ChartsRequest,
    PanelsRequest,
)

if TYPE_CHECKING:
    from playwright.sync_api import Page

    from dlboard.conftest import ScriptPage

pytestmark = pytest.mark.browser

_BOXES = "".join(
    f'<button class="dl-panel-select" aria-checked="false" data-panel-name="{name}">{name}</button>'
    for name in "abc"
) + "".join(
    f'<div data-chart-id="{chart}"><button class="dl-chart-select" aria-checked="false">{chart}</button></div>'
    for chart in ("a1", "a2", "b1")
)


def _bar(bar_id: str, delete_to: str) -> str:
    return f"""<div id="{bar_id}" hidden><span class="dl-selection-count"></span>
  <button data-dl-selection-to="{delete_to}">Delete</button><button data-dl-selection-clear>Clear</button></div>"""


_PAGE = f"""
<div id="boxes">{_BOXES}</div>
<button class="dl-panel-select-all" aria-checked="false">Select all</button>
<div data-dl-selectable-panels='["a", "c", "off this page"]'></div>
{_bar(PANEL_SELECTION_BAR_ID, DELETE_PANELS_STORE_ID)}{_bar(CHART_SELECTION_BAR_ID, DELETE_CHARTS_STORE_ID)}
"""


def _edited(**panels: list[str]) -> str:
    """The page as the browser holds it, with these panels, of these charts."""
    return BasicExperimentPage(
        id=1,
        name="p",
        panels=[
            PanelInstance(name=name, charts=[ChartInstance(id=chart, chart_type="line") for chart in charts])
            for name, charts in panels.items()
        ],
    ).model_dump_json()


def _ticked(page: Page) -> list[str]:
    return page.locator("#boxes [aria-checked=true]").all_inner_texts()


def _click(page: Page, *boxes: str) -> None:
    for box in boxes:
        page.get_by_text(box, exact=True).click()


def _open(script_page: ScriptPage) -> Page:
    page = script_page.page
    page.set_content(_PAGE)
    script_page.load(ASSETS[0][1])
    assert script_page.call(_KEEP_JS.source, _edited(a=["a1", "a2"], b=["b1"], c=[])) == NO_UPDATE
    return page


@pytest.mark.parametrize(
    ("bar_id", "clicks", "ticked", "said", "store", "asked"),
    [
        pytest.param(
            PANEL_SELECTION_BAR_ID,
            ["a", "c", "b", "b"],  # b, and not b again
            ["a", "c"],
            "2 panels selected",
            DELETE_PANELS_STORE_ID,
            PanelsRequest(panels=["a", "c"]),
            id="panels",
        ),
        pytest.param(
            CHART_SELECTION_BAR_ID,
            ["b1", "a1", "a1"],
            ["b1"],
            "1 chart selected",
            DELETE_CHARTS_STORE_ID,
            ChartsRequest(charts=["b1"]),
            id="charts",
        ),
    ],
)
def test_a_bar_acts_on_what_is_ticked_of_its_kind_until_nothing_is(  # noqa: PLR0913
    script_page: ScriptPage,
    bar_id: str,
    clicks: list[str],
    ticked: list[str],
    said: str,
    store: str,
    asked: PanelsRequest | ChartsRequest,
) -> None:
    page = _open(script_page)
    bar = page.locator(f"#{bar_id}")
    assert bar.is_hidden()

    _click(page, *clicks)

    assert _ticked(page) == ticked
    assert said in bar.inner_text()
    assert page.get_by_text("Delete").locator("visible=true").count() == 1  # the other kind's bar stays away

    bar.get_by_text("Delete").click()

    assert script_page.set_props == [(store, {"data": asked.model_dump()})]

    bar.get_by_text("Clear").click()

    assert _ticked(page) == []
    assert bar.is_hidden()


def test_the_selection_outlives_a_redraw_but_not_what_it_is_of_nor_its_page(script_page: ScriptPage) -> None:
    page = _open(script_page)
    _click(page, "a", "b", "a1", "b1")

    page.evaluate("(boxes) => { document.getElementById('boxes').innerHTML = boxes }", _BOXES)

    page.wait_for_function("document.querySelectorAll('[aria-checked=true]').length === 4")

    # A redraw that finds the same card in place says there which chart it is of now.
    page.evaluate("document.querySelector('[data-chart-id=a1]').dataset.chartId = 'other'")

    page.wait_for_function("document.querySelectorAll('[aria-checked=true]').length === 3")

    script_page.call(_KEEP_JS.source, _edited(b=["b1"], c=[]))

    assert _ticked(page) == ["b", "b1"]
    assert "1 panel selected" in page.locator(f"#{PANEL_SELECTION_BAR_ID}").inner_text()

    page.evaluate("(html) => { document.body.innerHTML = html }", _PAGE)  # another experiment's page
    script_page.call(_KEEP_JS.source, _edited(b=["b1"], c=[]))

    assert _ticked(page) == []


def test_select_all_ticks_every_panel_the_tab_shows_and_then_none_of_them(script_page: ScriptPage) -> None:
    page = _open(script_page)
    every = page.locator(".dl-panel-select-all")
    _click(page, "b", "c")  # b of another tab, say: neither selected nor deselected with these
    assert every.get_attribute("aria-checked") == "mixed"

    every.click()

    assert every.get_attribute("aria-checked") == "true"
    assert _ticked(page) == ["a", "b", "c"]
    assert "4 panels selected" in page.locator(f"#{PANEL_SELECTION_BAR_ID}").inner_text()

    every.click()

    assert every.get_attribute("aria-checked") == "false"
    assert _ticked(page) == ["b"]

    page.evaluate(  # a filter typed, that leaves another panel
        "document.querySelector('[data-dl-selectable-panels]').dataset.dlSelectablePanels = '[\"b\"]'"
    )

    page.wait_for_function("document.querySelector('.dl-panel-select-all').ariaChecked === 'true'")


def test_the_charts_the_server_finds_are_selected_with_those_that_are(script_page: ScriptPage) -> None:
    page = _open(script_page)
    _click(page, "b1")

    found = ChartsRequest(charts=["a1", "off this page"]).model_dump()
    assert script_page.call(_ADD_JS.source, found) == NO_UPDATE

    assert _ticked(page) == ["a1", "b1"]
    assert "3 charts selected" in page.locator(f"#{CHART_SELECTION_BAR_ID}").inner_text()
