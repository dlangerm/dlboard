"""
The experiment page's panels and address: `active_tab_disables_rename.js`, `gate_view_sync.js`, `live_switch_state.js`,
`live_last_fetch_label.js`, `open_on_click.js`, `panel_grid_columns.js`, `panel_grid_columns_refill.js`,
`panel_grid_followers.js`, `paging_side_effects.js`, `view_navigate.js`, `chart_deep_link.js` and
`_experiment_page_dragdrop.js`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pendulum
import pytest

from dlboard.conftest import NO_UPDATE, dom_id
from dlboard.serve._pages._experiment import _panel_area
from dlboard.serve._pages._experiment._live_updates import _LIVE_LAST_FETCH_LABEL_JS, _LIVE_SWITCH_STATE_JS
from dlboard.serve._pages._experiment._notes import _OPEN_ON_CLICK_JS
from dlboard.serve._pages._experiment._paging import ChartPaging, Paging
from dlboard.serve._pages._experiment._panel_area_controls import (
    _ACTIVE_TAB_DISABLES_RENAME_JS,
    _PAGING_SIDE_EFFECTS_JS,
)
from dlboard.serve._pages._experiment._panel_controls import (
    _PANEL_GRID_COLUMNS_JS,
    _PANEL_GRID_COLUMNS_REFILL_JS,
    _PANEL_GRID_FOLLOWERS_JS,
    CHART_PANEL_MOVE_STORE_ID,
    CHART_REORDER_STORE_ID,
    PANEL_REORDER_STORE_ID,
    ChartPanelMoveRequest,
    ChartReorderRequest,
    PanelReorderRequest,
)
from dlboard.serve._pages._experiment._panel_view import _UNGROUPED_TAB_VALUE, PANEL_GRID, PANEL_GRID_COLUMNS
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
        (_OPEN_ON_CLICK_JS.source, [None], NO_UPDATE),
        (_OPEN_ON_CLICK_JS.source, [2], True),
        (_PANEL_GRID_COLUMNS_JS.source, [3], 3),
        (_PANEL_GRID_COLUMNS_JS.source, [None], NO_UPDATE),
        (_PANEL_GRID_COLUMNS_JS.source, [""], NO_UPDATE),
        (_PANEL_GRID_COLUMNS_JS.source, [2.5], NO_UPDATE),
    ],
    ids=[
        "ungrouped-tab-no-rename",
        "named-tab-renames",
        "experiment-synced",
        "comparison-not-synced",
        "nothing-held",
        "live-on",
        "live-off",
        "notes-unclicked",
        "notes-clicked",
        "columns-whole",
        "columns-cleared",
        "columns-empty",
        "columns-partial",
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


_PAGE = json.dumps({"panels": [{"name": "p", "grid_columns": 3}, {"name": "q", "grid_columns": None}]})


@pytest.mark.parametrize(
    ("panel", "columns", "focused", "refilled"),
    [
        ("p", None, False, 3),  # cleared and left: the saved count again
        ("p", "", True, NO_UPDATE),  # still being typed in
        ("p", 4, False, NO_UPDATE),
        ("q", None, False, NO_UPDATE),  # nothing saved to show
    ],
)
def test_a_column_count_left_cleared_shows_the_saved_one_again(
    script_page: ScriptPage, panel: str, columns: object, focused: bool, refilled: object
) -> None:
    field = PANEL_GRID_COLUMNS.of(panel)
    script_page.page.evaluate(
        "(id) => { document.body.innerHTML = '<input>'; document.body.firstChild.id = id; }", dom_id(field)
    )
    if focused:
        script_page.page.focus("input")

    fired = {f"{dom_id(field)}.n_blur": 1}
    assert (
        script_page.call(_PANEL_GRID_COLUMNS_REFILL_JS.source, columns, 1, _PAGE, triggered=fired) == refilled
    )


@pytest.mark.parametrize(("columns", "count", "cols"), [(3, "3", "2"), (1, "1", "1"), (None, None, None)])
def test_a_chart_that_follows_its_panels_columns_follows_a_change_at_once(
    script_page: ScriptPage, columns: int | None, count: str | None, cols: str | None
) -> None:
    page = script_page.page
    page.evaluate(
        "(id) => { document.body.innerHTML = '<div><div data-dl-follow-panel-columns><i></i><i></i></div></div>';"
        " document.body.firstChild.id = id; }",
        dom_id(PANEL_GRID.of("p")),
    )
    fired = {f"{dom_id(PANEL_GRID_COLUMNS.of('p'))}.value": columns}

    script_page.call(
        _PANEL_GRID_FOLLOWERS_JS.source, [2, columns], [{"panel": "o"}, {"panel": "p"}], triggered=fired
    )

    follower = page.locator("[data-dl-follow-panel-columns]")
    assert follower.get_attribute("data-dl-columns") == count
    assert (follower.evaluate("(f) => f.style.getPropertyValue('--sg-cols')") or None) == cols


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
<div class="dl-tab-target" data-tab="losses" style="height: 30px"><span>losses</span></div>
<div class="dl-panel-item-header" style="height: 40px">
  <span class="dl-panel-drag-handle" draggable="true" data-panel-name="a">grip a</span></div>
<div class="dl-panel-body" data-panel-name="a" style="display: flex; height: 100px">
  <div class="dl-chart-item" style="width: 200px"><span class="dl-chart-drag-handle" draggable="true" data-panel-name="a"
    data-chart-index="0">chart a0</span></div>
  <div class="dl-chart-item" style="width: 200px"><span class="dl-chart-drag-handle" draggable="true" data-panel-name="a"
    data-chart-index="1">chart a1</span></div></div>
<div class="dl-panel-item-header" style="height: 40px">
  <span class="dl-panel-drag-handle" draggable="true" data-panel-name="b">grip b</span></div>
<div class="dl-panel-body" data-panel-name="b" style="height: 100px">
  <div class="dl-chart-item" style="width: 200px"><span class="dl-chart-drag-handle" draggable="true" data-panel-name="b"
    data-chart-index="0">chart b0</span></div></div>
"""

_REQUESTS: dict[str, type[BaseModel]] = {
    PANEL_REORDER_STORE_ID: PanelReorderRequest,
    CHART_REORDER_STORE_ID: ChartReorderRequest,
    CHART_PANEL_MOVE_STORE_ID: ChartPanelMoveRequest,
    TAB_DROP_STORE_ID: TabDropRequest,
    CHART_TAB_DROP_STORE_ID: ChartTabDropRequest,
}


@pytest.mark.parametrize(
    ("dragged", "onto", "right", "asked"),
    [
        ("grip a", "grip b", True, PanelReorderRequest(panel="a", target="b", after=True)),
        ("grip b", "grip a", False, PanelReorderRequest(panel="b", target="a", after=False)),
        ("grip a", "losses", False, TabDropRequest(panel="a", tab="losses")),
        ("chart a0", "chart a1", True, ChartReorderRequest(panel="a", index=0, target_index=1, after=True)),
        (
            "chart a1",
            "chart b0",
            False,
            ChartPanelMoveRequest(panel="a", index=1, target_panel="b", target_index=0, after=False),
        ),
        ("chart a0", "losses", False, ChartTabDropRequest(panel="a", index=0, tab="losses")),
        ("chart a0", "chart a0", True, None),  # dropped where it was
        ("grip a", "grip a", True, None),
    ],
)
def test_a_drop_asks_for_the_move_it_shows(
    script_page: ScriptPage, dragged: str, onto: str, right: bool, asked: BaseModel | None
) -> None:
    page = script_page.page
    page.set_content(_PANELS)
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


def test_nothing_is_asked_while_nothing_is_dragged(script_page: ScriptPage) -> None:
    script_page.page.set_content(_PANELS)
    script_page.load(_HERE / "_experiment_page_dragdrop.js")

    script_page.page.dispatch_event(".dl-tab-target", "drop")

    assert script_page.set_props == []
