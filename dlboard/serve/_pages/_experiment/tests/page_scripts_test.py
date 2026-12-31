"""
The experiment page's panels and address: `active_tab_disables_rename.js`, `gate_view_sync.js`, `live_switch_state.js`,
`live_last_fetch_label.js`, `paging_side_effects.js`, `view_navigate.js`, `chart_deep_link.js` and
`_experiment_page_dragdrop.js`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pendulum
import pytest

from dlboard.conftest import NO_UPDATE
from dlboard.serve._pages._experiment import _panel_area
from dlboard.serve._pages._experiment._live_updates import _LIVE_LAST_FETCH_LABEL_JS, _LIVE_SWITCH_STATE_JS
from dlboard.serve._pages._experiment._page_selection import NEW_TAB_PANELS_STORE_ID, PanelsRequest
from dlboard.serve._pages._experiment._paging import ChartPaging, Paging
from dlboard.serve._pages._experiment._panel_area_controls import (
    _ACTIVE_TAB_DISABLES_RENAME_JS,
    _PAGING_SIDE_EFFECTS_JS,
)
from dlboard.serve._pages._experiment._panel_controls import (
    CHART_MOVE_STORE_ID,
    PANEL_REORDER_STORE_ID,
    ChartMoveRequest,
    PanelReorderRequest,
)
from dlboard.serve._pages._experiment._panel_view import _UNGROUPED_TAB_VALUE
from dlboard.serve._pages._experiment._tab_controls import (
    CHART_TAB_DROP_STORE_ID,
    TAB_DROP_STORE_ID,
    ChartTabDropRequest,
    TabDropRequest,
)
from dlboard.serve._pages._experiment._views import _GATE_VIEW_SYNC_JS
from dlboard.serve._pages._experiment._views import _NAVIGATE_JS as _VIEW_NAVIGATE_JS

if TYPE_CHECKING:
    from pydantic import BaseModel

    from dlboard.conftest import ScriptPage

_HERE = Path(_panel_area.__file__).parent


@pytest.mark.parametrize(
    ("script", "args", "returned"),
    [
        (_ACTIVE_TAB_DISABLES_RENAME_JS.source, [_UNGROUPED_TAB_VALUE], True),
        (_ACTIVE_TAB_DISABLES_RENAME_JS.source, ["losses"], False),
        (_GATE_VIEW_SYNC_JS.source, ['{"experiment_id": 3}'], '{"experiment_id": 3}'),
        (_GATE_VIEW_SYNC_JS.source, ['{"experiment_id": null}'], NO_UPDATE),
        (_GATE_VIEW_SYNC_JS.source, [None], NO_UPDATE),
        (_LIVE_SWITCH_STATE_JS.source, [True], [False, {}, {"display": "none"}]),
        (_LIVE_SWITCH_STATE_JS.source, [False], [True, {"display": "none"}, {}]),
    ],
    ids=[
        "ungrouped-tab-no-rename",
        "named-tab-renames",
        "experiment-synced",
        "comparison-not-synced",
        "nothing-held",
        "live-on",
        "live-off",
    ],
)
def test_a_small_page_script_answers_as_its_control_needs(
    script_page: ScriptPage, script: str, args: list[object], returned: object
) -> None:
    assert script_page.call(script, *args) == returned


@pytest.mark.parametrize(
    ("ago", "label"),
    [
        (-5, "Fetched just now"),
        (0, "Fetched just now"),
        (30, "Fetched 30s ago"),
        (90, "Fetched 2m ago"),
        (600, "Fetched 10m ago"),
    ],
)
def test_the_live_label_says_how_long_ago_the_page_fetched(
    script_page: ScriptPage, ago: int, label: str
) -> None:
    fetched = pendulum.now("UTC").subtract(seconds=ago).to_iso8601_string()

    assert script_page.call(_LIVE_LAST_FETCH_LABEL_JS.source, 1, fetched) == label
    assert script_page.call(_LIVE_LAST_FETCH_LABEL_JS.source, 1, None) == NO_UPDATE


def _paging(panel_page: int, chart_pages: dict[str, int]) -> str:
    """The paging store's data, as the page is sent it."""
    paging = Paging(
        panel_page=panel_page, charts={name: ChartPaging(page=page) for name, page in chart_pages.items()}
    )
    return paging.model_dump_json()


@pytest.mark.parametrize(
    ("then", "scrolled_to"),
    [
        pytest.param(_paging(2, {}), "panel-area", id="panels-flipped"),  # back to the top of the panels
        pytest.param(_paging(1, {"b": 2}), "b", id="charts-flipped"),  # back to the top of its charts
        pytest.param(_paging(1, {}), None, id="redrawn"),  # drawn again as it was: left where it is
    ],
)
def test_a_flipped_page_is_mirrored_to_the_address_and_scrolled_back_to_its_top(
    script_page: ScriptPage, then: str, scrolled_to: str | None
) -> None:
    page = script_page.page
    page.set_content(
        '<div style="height: 300px"></div><div id="panel-area"><div data-panel-name="a" style="height: 2000px"></div>'
        '<div data-panel-name="b" style="height: 2000px"></div></div>'
    )
    script_page.call(_PAGING_SIDE_EFFECTS_JS.source, _paging(1, {}))
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    bottom: int = page.evaluate("window.scrollY")

    assert script_page.call(_PAGING_SIDE_EFFECTS_JS.source, then) == NO_UPDATE

    assert script_page.query.get("panels_page") == (json.loads(then)["query"]["panels_page"] or None)
    top = {"panel-area": "#panel-area", "b": "[data-panel-name=b]"}.get(scrolled_to or "")
    at = page.evaluate(
        "(top) => top ? document.querySelector(top).getBoundingClientRect().top : window.scrollY", top
    )
    assert at == (0 if top else bottom)


@pytest.mark.parametrize(
    ("picked", "suppress", "returned", "at"),
    [
        (
            "5",
            False,
            [NO_UPDATE, NO_UPDATE],
            "/experiment/1?view=5&run=7",
        ),  # the run looked at stays, the rest goes
        ("shared", False, [NO_UPDATE, NO_UPDATE], "/experiment/1?run=7"),
        ("3", False, [NO_UPDATE, NO_UPDATE], "/experiment/1?view=3&run=7&open=[%22a%22]"),  # already there
        ("5", True, [NO_UPDATE, False], "/experiment/1?view=3&run=7&open=[%22a%22]"),  # an edit's, skipped
    ],
)
def test_a_view_picked_is_gone_to_keeping_the_run_looked_at(
    script_page: ScriptPage, picked: str, suppress: bool, returned: list[object], at: str
) -> None:
    before = "/experiment/1?view=3&run=7&open=[%22a%22]"
    script_page.page.evaluate("(at) => history.replaceState(null, '', at)", before)

    assert script_page.call(_VIEW_NAVIGATE_JS.source, picked, 3, suppress, "?view=3") == returned

    assert script_page.page.evaluate("location.pathname + location.search") == at
    assert script_page.pushes == ([] if at == before else [at])


def test_a_view_picked_where_the_router_already_is_is_loaded_afresh(script_page: ScriptPage) -> None:
    page = script_page.page
    page.evaluate("history.replaceState(null, '', '/experiment/1?view=3')")

    with page.expect_navigation():
        script_page.call(_VIEW_NAVIGATE_JS.source, "5", 3, False, "?view=5")

    assert page.evaluate("location.pathname + location.search") == "/experiment/1?view=5"


@pytest.mark.parametrize(
    ("button", "copied"), [("chart", "?view=2&compare=1&chart=c1"), ("page", "?view=2&compare=1")]
)
def test_a_link_to_a_chart_or_the_page_is_copied(script_page: ScriptPage, button: str, copied: str) -> None:
    page = script_page.page
    script_page.visit("?view=2&compare=1")
    page.set_content(
        '<button data-dl-copy-chart-link="c1">chart</button><button data-dl-copy-page-link>page</button>'
    )
    page.evaluate(
        "document.addEventListener('copy', () => { window.dlCopied = document.activeElement.value; })"
    )
    script_page.load(_HERE / "chart_deep_link.js")

    page.click(f"text={button}")

    url = page.evaluate("window.dlCopied")
    assert url.removeprefix(page.evaluate("location.origin + location.pathname")) == copied
    assert page.locator(f"text={button}").get_attribute("data-dl-copied") == ""


def test_a_linked_chart_is_brought_into_view_once_drawn(script_page: ScriptPage) -> None:
    page = script_page.page
    script_page.visit("?chart=c2")
    page.set_content('<div style="height: 3000px"></div>')
    script_page.load(_HERE / "chart_deep_link.js")

    page.evaluate(
        "document.body.insertAdjacentHTML('beforeend', '<div data-chart-id=\"c2\" style=\"height: 100px\"></div>')"
    )

    chart = page.locator("[data-chart-id=c2]")
    page.wait_for_function(
        "document.querySelector('[data-chart-id=c2]').classList.contains('dl-chart-focus')"
    )
    assert chart.is_visible()
    assert chart.evaluate("(c) => c.getBoundingClientRect().top < innerHeight")


_PANELS = """
<button id="new-tab-button" style="height: 30px"><span>New tab</span></button>
<div class="dl-tab-target" data-tab="losses" style="height: 30px"><span>losses</span></div>
<div class="dl-panel-item-header" style="height: 40px">
  <span class="dl-panel-drag-handle" draggable="true" data-panel-name="a">grip a</span>
  <button class="dl-panel-select" data-panel-name="a">select a</button></div>
<div class="dl-panel-body" data-panel-name="a" style="display: flex; height: 100px">
  <div class="dl-chart-item" data-chart-id="a0" style="width: 200px"><span class="dl-chart-drag-handle"
    draggable="true">chart a0</span><button class="dl-chart-select">✓</button></div>
  <div class="dl-chart-item" data-chart-id="a1" style="width: 200px"><span class="dl-chart-drag-handle"
    draggable="true">chart a1</span><button class="dl-chart-select">✓</button></div></div>
<div class="dl-panel-item-header" style="height: 40px">
  <span class="dl-panel-drag-handle" draggable="true" data-panel-name="b">grip b</span>
  <button class="dl-panel-select" data-panel-name="b">select b</button></div>
<div class="dl-panel-body" data-panel-name="b" style="height: 100px">
  <div class="dl-chart-item" data-chart-id="b0" style="width: 200px"><span class="dl-chart-drag-handle"
    draggable="true">chart b0</span><button class="dl-chart-select">✓</button></div></div>
<div class="dl-panel-item-header" style="height: 40px">
  <span class="dl-panel-drag-handle" draggable="true" data-panel-name="c">grip c</span>
  <button class="dl-panel-select" data-panel-name="c">select c</button></div>
"""

_REQUESTS: dict[str, type[BaseModel]] = {
    PANEL_REORDER_STORE_ID: PanelReorderRequest,
    CHART_MOVE_STORE_ID: ChartMoveRequest,
    TAB_DROP_STORE_ID: TabDropRequest,
    NEW_TAB_PANELS_STORE_ID: PanelsRequest,
    CHART_TAB_DROP_STORE_ID: ChartTabDropRequest,
}


@pytest.mark.parametrize(
    ("dragged", "onto", "right", "asked"),
    [
        ("grip a", "grip b", True, PanelReorderRequest(panels=["a"], target="b", after=True)),
        ("grip b", "grip a", False, PanelReorderRequest(panels=["b"], target="a", after=False)),
        ("grip a", "losses", False, TabDropRequest(panels=["a"], tab="losses")),
        ("grip a", "New tab", False, PanelsRequest(panels=["a"])),
        ("chart a0", "New tab", False, None),  # which moves panels alone
        ("chart a0", "chart a1", True, ChartMoveRequest(charts=["a0"], panel="a", beside="a1", after=True)),
        ("chart a1", "chart b0", False, ChartMoveRequest(charts=["a1"], panel="b", beside="b0", after=False)),
        ("chart a0", "losses", False, ChartTabDropRequest(charts=["a0"], tab="losses")),
        ("chart a0", "chart a0", True, None),  # dropped where it was
        ("grip a", "grip a", True, None),
    ],
)
def test_a_drop_asks_for_the_move_it_shows(
    script_page: ScriptPage, dragged: str, onto: str, right: bool, asked: BaseModel | None
) -> None:
    page = script_page.page
    page.set_content(_PANELS)
    script_page.load(_HERE / "page_selection.js")
    script_page.load(_HERE / "_experiment_page_dragdrop.js")
    target = page.get_by_text(onto, exact=True).locator("..")  # the header, card or tab it labels
    box = target.bounding_box()
    assert box is not None
    # Past the middle of the target, along the way it lays out: across for a chart, down for a panel.
    at = {"x": box["width"] * (0.9 if right else 0.1), "y": box["height"] * (0.9 if right else 0.1)}

    page.get_by_text(dragged, exact=True).drag_to(target, target_position=at)

    requests = [_REQUESTS[str(store)].model_validate(props["data"]) for store, props in script_page.set_props]
    assert requests == ([asked] if asked else [])
    assert page.locator(".dl-tab-drop-target, .dl-panel-body-drop-target").count() == 0
    assert page.evaluate(
        "[...document.querySelectorAll('[class$=drop-indicator]')].every((i) => i.style.display === 'none')"
    )


@pytest.mark.parametrize(
    ("dragged", "onto", "asked"),
    [
        ("grip c", "losses", TabDropRequest(panels=["c", "a"], tab="losses")),  # the dragged one first
        ("grip a", "New tab", PanelsRequest(panels=["a", "c"])),
        ("grip a", "grip b", PanelReorderRequest(panels=["a", "c"], target="b", after=True)),
        ("grip a", "grip c", None),  # onto one of them
        ("grip b", "losses", TabDropRequest(panels=["b"], tab="losses")),  # not one of them: alone
        (
            "chart b0",
            "losses",
            ChartTabDropRequest(charts=["b0", "a0"], tab="losses"),
        ),  # charts, not the panels
        ("chart b0", "chart a1", ChartMoveRequest(charts=["b0", "a0"], panel="a", beside="a1", after=False)),
    ],
)
def test_dragging_one_that_is_selected_takes_every_selected_one(
    script_page: ScriptPage, dragged: str, onto: str, asked: BaseModel | None
) -> None:
    page = script_page.page
    page.set_content(_PANELS)
    script_page.load(_HERE / "page_selection.js")
    script_page.load(_HERE / "_experiment_page_dragdrop.js")
    page.get_by_text("select a", exact=True).click()
    page.get_by_text("select c", exact=True).click()
    page.locator("[data-chart-id=a0] .dl-chart-select").click()
    page.locator("[data-chart-id=b0] .dl-chart-select").click()
    target = page.get_by_text(onto, exact=True).locator("..")

    page.get_by_text(dragged, exact=True).drag_to(target, target_position={"x": 5, "y": 25})

    requests = [_REQUESTS[str(store)].model_validate(props["data"]) for store, props in script_page.set_props]
    assert requests == ([asked] if asked else [])


def test_nothing_is_asked_while_nothing_is_dragged(script_page: ScriptPage) -> None:
    script_page.page.set_content(_PANELS)
    script_page.load(_HERE / "page_selection.js")
    script_page.load(_HERE / "_experiment_page_dragdrop.js")

    script_page.page.dispatch_event(".dl-tab-target", "drop")

    assert script_page.set_props == []
