"""
The scripts behind editing a chart: `chart_editor_cancel.js`, `chart_editor_mark.js`, `chart_editor_remount.js`,
`chart_editor_stale_draft.js`, `chart_param_clear.js`, `chart_param_table_rows.js`, `chart_param_table_value.js`,
`layer_set_on_change.js`, `suggest_add.js`, `chart_view_state.js` and `chart_view_state_saved.js`.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import ANY

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard.conftest import NO_UPDATE, dom_id
from dlboard.serve._pages._experiment import _chart_editor
from dlboard.serve._pages._experiment._chart_editor import _CANCEL_JS, _MARK_JS, _REMOUNT_JS, _STALE_DRAFT_JS
from dlboard.serve._pages._experiment._chart_settings_form import (
    _CHART_PARAM_CLEAR_JS,
    _CHART_PARAM_TABLE,
    _CHART_PARAM_TABLE_ADD,
    _CHART_PARAM_TABLE_REMOVE,
    _TABLE_ROWS_JS,
    _TABLE_VALUE_JS,
)
from dlboard.serve._pages._experiment._chart_settings_layers import _SET_ON_CHANGE_JS
from dlboard.serve._pages._experiment._chart_suggestions import _SUGGEST_ADD_JS
from dlboard.serve._pages._experiment._chart_view_state import _SAVED_JS

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_VIEW_STATE_JS = Path(_chart_editor.__file__).with_name("chart_view_state.js")
_DRAFTS = [{"type": "chart-draft", "chart_id": "a"}, {"type": "chart-draft", "chart_id": "b"}]


@pytest.mark.parametrize(("clicks", "cancelled"), [(None, False), (1, True)])
def test_cancel_closes_the_editor_and_empties_every_draft(
    script_page: ScriptPage, clicks: int | None, cancelled: bool
) -> None:
    closed = script_page.call(_CANCEL_JS.source, clicks, _DRAFTS)

    assert closed == ([True, None, [None, None], None, ""] if cancelled else NO_UPDATE)


@pytest.mark.parametrize(
    ("target", "marked"),
    [
        ({"kind": "edit", "chart_id": "b"}, ["b"]),
        ({"kind": "add", "panel": "p"}, []),
        (None, []),
    ],
)
def test_the_card_of_the_chart_being_edited_is_marked_and_no_other(
    script_page: ScriptPage, target: dict[str, str] | None, marked: list[str]
) -> None:
    script_page.page.set_content(
        "".join(f'<div class="dl-chart-item" data-chart-id="{c}" data-dl-editing></div>' for c in "abc")
    )

    editing = script_page.call(_MARK_JS.source, target, _DRAFTS)

    assert editing == (marked[0] if marked else "")
    assert (
        script_page.page.eval_on_selector_all(
            "[data-dl-editing]", "(cards) => cards.map((c) => c.dataset.chartId)"
        )
        == marked
    )


@pytest.mark.parametrize(("target", "redrawn"), [({"kind": "edit", "chart_id": "a"}, True), (None, False)])
def test_cards_drawn_again_while_editing_have_the_draft_drawn_again(
    script_page: ScriptPage, target: dict[str, str] | None, redrawn: bool
) -> None:
    said = script_page.call(_REMOUNT_JS.source, _DRAFTS, target)

    assert isinstance(said, int) if redrawn else said == NO_UPDATE


@pytest.mark.parametrize(
    ("drafts", "target", "emptied"),
    [
        (["drawn", None], None, [None, None]),  # landed after the editor closed
        (["drawn", None], {"kind": "edit", "chart_id": "a"}, NO_UPDATE),
        ([None, None], None, NO_UPDATE),
    ],
)
def test_a_draft_that_lands_after_the_editor_closed_is_emptied(
    script_page: ScriptPage, drafts: list[str | None], target: dict[str, str] | None, emptied: object
) -> None:
    assert script_page.call(_STALE_DRAFT_JS.source, drafts, target, _DRAFTS) == emptied


@pytest.mark.parametrize(
    ("script", "args", "returned"),
    [
        (_CHART_PARAM_CLEAR_JS.source, [None], NO_UPDATE),
        (_CHART_PARAM_CLEAR_JS.source, [1], None),
        (_SET_ON_CHANGE_JS.source, ["anything"], True),
        (_SUGGEST_ADD_JS.bind(1000), [["a", "b"], 40], ["Add selected (2)", False]),
        (_SUGGEST_ADD_JS.bind(1000), [[], 42], ["Add all 42", False]),
        (_SUGGEST_ADD_JS.bind(1000), [[], 2345], ["Add 1000 of 2345", False]),
        (_SUGGEST_ADD_JS.bind(1000), [None, None], ["Add all 0", True]),
    ],
    ids=[
        "clear-unclicked",
        "clear-clicked",
        "layer-ticked",
        "two-ticked",
        "none-ticked",
        "past-the-limit",
        "nothing-listed",
    ],
)
def test_a_small_form_script_answers_as_its_field_needs(
    script_page: ScriptPage, script: str, args: list[object], returned: object
) -> None:
    assert script_page.call(script, *args) == returned


_TABLE = dom_id(_CHART_PARAM_TABLE.of("colors"))
_ROWS = [
    {"key": "loss", "label": "Loss", "fixed": True, "color": "red", "width": None},
    {"key": "acc", "color": "", "width": 2},
    {"key": "", "color": "blue"},
]


@pytest.mark.parametrize(
    ("fired", "saving"),
    [
        ([f"{_TABLE}.cellValueChanged"], NO_UPDATE),
        (["save.n_clicks"], 3),
        ([f"{_TABLE}.virtualRowData", "save.n_clicks"], 3),
    ],
    ids=["edited", "saved", "edited-and-saved"],
)
def test_each_table_is_the_mapping_of_its_named_rows_and_filled_cells_and_a_save_is_passed_on_with_them(
    script_page: ScriptPage, fired: list[str], saving: object
) -> None:
    tables = [_CHART_PARAM_TABLE.of(field) for field in ("colors", "layers", "loading")]
    script_page.grid(_TABLE, _ROWS)
    script_page.grid(dom_id(tables[1]), [{"key": "mask"}])

    told = script_page.call(_TABLE_VALUE_JS.source, None, None, 3, tables, triggered=dict.fromkeys(fired))

    assert told == [[{"loss": {"color": "red"}, "acc": {"width": 2}}, {"mask": {}}, NO_UPDATE], saving]


@pytest.mark.parametrize("selected", [[0, 1], [1], []])
def test_remove_deletes_the_checked_rows_but_never_one_the_chart_supplies(
    script_page: ScriptPage, selected: list[int]
) -> None:
    script_page.grid(_TABLE, _ROWS, selected=selected)
    fired = {f"{dom_id(_CHART_PARAM_TABLE_REMOVE.of('colors'))}.n_clicks": 1}

    assert script_page.call(_TABLE_ROWS_JS.source, None, 1, triggered=fired) == [NO_UPDATE, True]
    assert script_page.grid_state(_TABLE)["selected"] == [i for i in selected if not _ROWS[i].get("fixed")]


def test_add_appends_a_row_and_opens_its_name_for_typing(script_page: ScriptPage) -> None:
    script_page.grid(_TABLE, _ROWS)
    fired = {f"{dom_id(_CHART_PARAM_TABLE_ADD.of('colors'))}.n_clicks": 1}

    assert script_page.call(_TABLE_ROWS_JS.source, 1, None, triggered=fired) == [NO_UPDATE, NO_UPDATE]

    grid = script_page.grid_state(_TABLE)
    assert grid["rows"] == [*_ROWS, {}]
    assert grid["editing"] == {"rowIndex": len(_ROWS), "colKey": "key"}


_KEYS = st.sampled_from(["a", "b"])
_STATES = st.none() | st.dictionaries(st.sampled_from(["shown", "hidden"]), st.integers(0, 3), min_size=1)


@settings(max_examples=30, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    writes=st.lists(st.tuples(_KEYS, _STATES), max_size=4),
    looks=st.lists(st.tuples(_KEYS, st.dictionaries(st.just("legend"), st.booleans())), max_size=3),
)
def test_a_viewers_change_is_kept_for_the_tab_and_marks_its_cards(
    script_page: ScriptPage,
    writes: list[tuple[str, dict[str, int] | None]],
    looks: list[tuple[str, dict[str, bool]]],
) -> None:
    page = script_page.page
    script_page.reload()  # a tab of its own, so each example loads `chart_view_state.js` once
    page.set_content(
        '<div class="dl-chart-item" data-dl-view-key="a"></div><div class="dl-chart-item" data-dl-view-key="b"></div>'
    )
    page.evaluate("sessionStorage.clear()")
    script_page.load(_VIEW_STATE_JS)
    for key, state in writes:
        page.evaluate("([key, state]) => window.dlChartViewState.write(key, state)", [key, state])
    for key, change in looks:
        page.evaluate("([key, change]) => window.dlChartViewState.setLocal(key, change)", [key, change])
    script_page.load(_VIEW_STATE_JS)  # read again from the tab's storage, as a page drawn again does

    for key in "ab":
        state = dict(writes).get(key)
        local = {k: v for looked, change in looks if looked == key for k, v in change.items()}
        assert page.evaluate("(key) => window.dlChartViewState.read(key)", key) == state
        assert page.evaluate("(key) => window.dlChartViewState.local(key)", key) == local
        page.evaluate("(key) => window.dlChartViewState.mark(key)", key)
        changed = page.locator(f'[data-dl-view-key="{key}"][data-dl-view-changed]').count()
        assert changed == (state is not None)


def test_a_view_change_is_kept_per_view_of_the_experiment(script_page: ScriptPage) -> None:
    page = script_page.page
    script_page.visit("?view=1")
    script_page.load(_VIEW_STATE_JS)
    page.evaluate("window.dlChartViewState.write('a', {shown: 1})")

    script_page.visit("?view=2")

    assert page.evaluate("window.dlChartViewState.read('a')") is None


def test_a_cards_bar_saves_or_drops_the_change(script_page: ScriptPage) -> None:
    page = script_page.page
    page.set_content(
        '<div class="dl-chart-item" data-dl-view-key="a"><div class="dl-chart-view-bar" data-dl-save-store="saves">'
        '<button class="dl-chart-view-save">Save</button><button class="dl-chart-view-reset">Reset</button></div></div>'
    )
    script_page.load(_VIEW_STATE_JS)
    page.evaluate("window.dlChartViewState.write('a', {shown: 1})")
    page.evaluate(
        "document.addEventListener(window.dlChartViewState.event, (e) => { window.dlRedraw = e.detail.key; })"
    )

    page.click("text=Save")
    page.click("text=Reset")

    assert script_page.set_props == [
        ("saves", {"data": {"chart_id": "a", "state": {"shown": 1}, "nonce": ANY}})
    ]
    assert page.evaluate("[window.dlChartViewState.read('a'), window.dlRedraw]") == [None, "a"]
    assert page.locator("[data-dl-view-changed]").count() == 0


@pytest.mark.parametrize(("chart_id", "returned"), [(None, NO_UPDATE), ("a", "a")])
def test_a_change_saved_as_the_charts_own_is_forgotten(
    script_page: ScriptPage, chart_id: str | None, returned: object
) -> None:
    script_page.load(_VIEW_STATE_JS)
    script_page.page.evaluate("window.dlChartViewState.write('a', {shown: 1})")

    assert script_page.call(_SAVED_JS.source, chart_id) == returned

    assert script_page.page.evaluate("window.dlChartViewState.read('a')") == (
        None if chart_id else {"shown": 1}
    )
