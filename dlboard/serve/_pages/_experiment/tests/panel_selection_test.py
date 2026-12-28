"""Which panels are selected, in the page alone: `panel_selection.js` and `panel_selection_keep.js`."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from dlboard.conftest import NO_UPDATE
from dlboard.models import PanelInstance
from dlboard.serve._pages._experiment._page_model import BasicExperimentPage
from dlboard.serve._pages._experiment._panel_selection import (
    _KEEP_JS,
    ASSETS,
    DELETE_PANELS_STORE_ID,
    PANEL_SELECTION_BAR_ID,
    PANEL_SELECTION_COUNT_ID,
    PanelsRequest,
)

if TYPE_CHECKING:
    from playwright.sync_api import Page

    from dlboard.conftest import ScriptPage

pytestmark = pytest.mark.browser

_BOXES = "".join(
    f'<button class="dl-panel-select" aria-checked="false" data-panel-name="{name}">{name}</button>'
    for name in "abc"
)
_PAGE = f"""
<div id="panels">{_BOXES}</div>
<div id="{PANEL_SELECTION_BAR_ID}" hidden>
  <span id="{PANEL_SELECTION_COUNT_ID}"></span>
  <button data-dl-panels-to="{DELETE_PANELS_STORE_ID}">Delete</button>
  <button data-dl-panels-clear>Clear</button>
</div>
"""


def _edited(*panels: str) -> str:
    """The page as the browser holds it, with these panels."""
    return BasicExperimentPage(
        id=1, name="p", panels=[PanelInstance(name=name) for name in panels]
    ).model_dump_json()


def _ticked(page: Page) -> list[str]:
    return page.locator(".dl-panel-select[aria-checked=true]").all_inner_texts()


def _open(script_page: ScriptPage) -> Page:
    page = script_page.page
    page.set_content(_PAGE)
    script_page.load(ASSETS[0][1])
    assert script_page.call(_KEEP_JS.source, _edited("a", "b", "c")) == NO_UPDATE
    return page


def test_the_bar_acts_on_the_ticked_panels_until_none_are(script_page: ScriptPage) -> None:
    page = _open(script_page)
    bar = page.locator(f"#{PANEL_SELECTION_BAR_ID}")
    assert bar.is_hidden()

    for name in ("a", "c", "b", "b"):  # b, and not b again
        page.get_by_role("button", name=name, exact=True).click()

    assert _ticked(page) == ["a", "c"]
    assert "2 panels selected" in bar.inner_text()

    page.get_by_text("Delete").click()

    [(store, props)] = script_page.set_props
    assert store == DELETE_PANELS_STORE_ID
    assert PanelsRequest.model_validate(props["data"]) == PanelsRequest(panels=["a", "c"])

    page.get_by_text("Clear").click()

    assert _ticked(page) == []
    assert bar.is_hidden()


def test_the_selection_outlives_a_redraw_but_not_its_panels_nor_its_page(script_page: ScriptPage) -> None:
    page = _open(script_page)
    page.get_by_text("a", exact=True).click()
    page.get_by_text("b", exact=True).click()

    page.evaluate("(boxes) => { document.getElementById('panels').innerHTML = boxes }", _BOXES)

    page.wait_for_function("document.querySelectorAll('[aria-checked=true]').length === 2")

    script_page.call(_KEEP_JS.source, _edited("b", "c"))

    assert _ticked(page) == ["b"]
    assert page.locator(f"#{PANEL_SELECTION_COUNT_ID}").inner_text() == "1 panel selected"

    page.evaluate("(html) => { document.body.innerHTML = html }", _PAGE)  # another experiment's page
    script_page.call(_KEEP_JS.source, _edited("b", "c"))

    assert _ticked(page) == []
