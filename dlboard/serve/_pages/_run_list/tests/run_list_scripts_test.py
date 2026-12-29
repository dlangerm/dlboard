"""
A run list's scripts: `action_gate.js`, `cell_gate.js`, `click_gate.js`, `selection_bar.js`, `clear_selection.js`,
`hparam_cols_changed.js`, `reload_page.js` and `apply_row_updates.js`.
"""

from __future__ import annotations

from contextlib import nullcontext
from typing import TYPE_CHECKING

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard.conftest import NO_UPDATE, dom_id
from dlboard.models import PinColor, ViewId
from dlboard.serve._pages._run_list import RunAction, RunActionRequest
from dlboard.serve._pages._run_list._bar import (
    _ACTION_GATE_JS,
    _CELL_GATE_JS,
    _CLEAR_SELECTION_JS,
    _CLICK_GATE_JS,
    _SELECTION_BAR_JS,
)
from dlboard.serve._pages._run_list._columns_picker import _COLS_CHANGED_JS
from dlboard.serve._pages._run_list._delete import _RELOAD_PAGE_JS
from dlboard.serve._pages._run_list._ids import RunListSurface, action_button
from dlboard.serve._pages._run_list._rows import _APPLY_JS

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_ONE_PAGE = settings(max_examples=40, suppress_health_check=[HealthCheck.function_scoped_fixture])
_BUTTONS = action_button(RunListSurface.EXPERIMENT)


@st.composite
def _buttons(draw: st.DrawFn) -> dict[str, str]:
    """A button of the bar's, as the server draws one: naming the colour or comparison its action takes."""
    action: RunAction = draw(st.sampled_from(RunAction))
    match action:
        case RunAction.PIN | RunAction.UNPIN | RunAction.COMPARE_PINS:
            return _BUTTONS.of(action, color=draw(st.sampled_from(PinColor)))
        case RunAction.COMPARE_ADD:
            return _BUTTONS.of(action, comparison_id=ViewId(draw(st.integers(1, 9))))
        case (
            RunAction.DRAW
            | RunAction.HIDE
            | RunAction.DIFF
            | RunAction.DELETE
            | RunAction.REMOVE
            | RunAction.COMPARE_NEW
            | RunAction.KEEP
            | RunAction.RELEASE
            | RunAction.TAG
            | RunAction.UNTAG
        ):
            return _BUTTONS.of(action)


@_ONE_PAGE
@given(
    button=_buttons(),
    clicks=st.sampled_from([None, 0, 1, 2]),
    rows=st.lists(st.integers(1, 9), max_size=3).map(
        lambda ids: [{"run_id": i, "name": f"run {i}"} for i in ids]
    ),
    typed=st.sampled_from([[], [None], [""], ["  "], ["best"], [" best "]]),
)
def test_a_click_asks_for_nothing_or_for_what_the_server_accepts(
    script_page: ScriptPage,
    button: dict[str, str],
    clicks: int | None,
    rows: list[dict[str, object]],
    typed: list[str],
) -> None:
    fired = {f"{dom_id(button)}.n_clicks": clicks}

    asked = script_page.call(_ACTION_GATE_JS.source, [clicks], rows, typed, triggered=fired)

    action = RunAction(button["action"])
    tag = (typed[0] or "").strip() if typed else ""
    can_ask = (
        bool(clicks)
        and (bool(rows) or action is RunAction.COMPARE_PINS)
        and (bool(tag) or action not in {RunAction.TAG, RunAction.UNTAG})
    )
    if not can_ask:
        assert asked == NO_UPDATE
        return
    request = RunActionRequest.model_validate(asked)
    assert (request.action, request.run_ids) == (action, frozenset(row["run_id"] for row in rows))
    assert request.tag == (tag if action in {RunAction.TAG, RunAction.UNTAG} else None)


@pytest.mark.parametrize(
    ("cell", "asked"),
    [
        (None, False),
        ({"value": None}, False),
        ({"value": {"action": "draw", "run_ids": [3]}}, True),
    ],
)
def test_a_cell_asks_for_what_it_hands_the_grid_each_time(
    script_page: ScriptPage, cell: dict[str, object] | None, asked: bool
) -> None:
    first = script_page.call(_CELL_GATE_JS.source, cell)
    script_page.page.wait_for_timeout(2)
    second = script_page.call(_CELL_GATE_JS.source, cell)

    if not asked:
        assert first == second == NO_UPDATE
        return
    assert isinstance(first, dict)
    assert isinstance(second, dict)
    assert RunActionRequest.model_validate(first).action is RunAction.DRAW
    assert first["at"] < second["at"]  # asking twice is two requests


@pytest.mark.parametrize(("clicks", "clicked"), [(None, False), (0, False), (1, True)])
def test_a_confirmation_is_heard_only_once_clicked(
    script_page: ScriptPage, clicks: int | None, clicked: bool
) -> None:
    heard = script_page.call(_CLICK_GATE_JS.source, clicks)

    assert isinstance(heard, int) if clicked else heard == NO_UPDATE


@pytest.mark.parametrize(
    ("selected", "count"),
    [(None, 0), ({"ids": []}, 0), ({"ids": [1, 2]}, 2), ([], 0), ([{"run_id": 1}], 1)],
)
def test_the_bar_shows_once_a_row_is_selected_and_says_how_many(
    script_page: ScriptPage, selected: object, count: int
) -> None:
    shown = script_page.call(_SELECTION_BAR_JS.source, selected)

    assert shown == [{"display": "flex" if count else "none"}, str(count)]


@pytest.mark.parametrize(
    ("clicks", "ready", "cleared"), [(None, True, False), (1, True, True), (1, False, False)]
)
def test_clear_deselects_every_row_of_a_drawn_grid_once_clicked(
    script_page: ScriptPage, clicks: int | None, ready: bool, cleared: bool
) -> None:
    script_page.grid("grid", [{"run_id": 1}, {"run_id": 2}], selected=[0, 1], ready=ready)

    assert script_page.call(_CLEAR_SELECTION_JS.source, clicks, "grid") == NO_UPDATE
    assert (
        script_page.call(_CLEAR_SELECTION_JS.source, 1, None) == NO_UPDATE
    )  # no grid drawn: nothing to clear

    assert script_page.grid_state("grid")["selected"] == ([] if cleared else [0, 1])


@pytest.mark.parametrize(
    ("picked", "applied", "shown"),
    [(["a", "b"], ["b", "a"], False), (["a"], ["a", "b"], True), (None, [], False), (["a"], None, True)],
)
def test_apply_is_shown_only_while_the_columns_picked_differ_from_those_shown(
    script_page: ScriptPage, picked: list[str] | None, applied: list[str] | None, shown: bool
) -> None:
    style = script_page.call(_COLS_CHANGED_JS.source, picked, applied)

    assert style == ({"flexShrink": 0} if shown else {"display": "none", "flexShrink": 0})


@pytest.mark.parametrize(("at", "reloaded"), [(None, False), (123, True)])
def test_the_page_is_drawn_again_once_its_runs_are_deleted(
    script_page: ScriptPage, at: int | None, reloaded: bool
) -> None:
    script_page.page.evaluate("window.dlBeforeReload = true")

    with script_page.page.expect_navigation() if reloaded else nullcontext():
        assert script_page.call(_RELOAD_PAGE_JS.source, at) == NO_UPDATE

    assert script_page.page.evaluate("window.dlBeforeReload === undefined") == reloaded


_ROWS = [{"run_id": 1, "loss": 0.5, "_kept": False}, {"run_id": 2, "loss": 0.7, "_kept": False}]


def test_a_row_update_sets_shown_fields_by_column_and_others_on_the_row_and_reruns_the_filters(
    script_page: ScriptPage,
) -> None:
    script_page.grid("runs", _ROWS, columns=["loss"])
    update = {
        "grid": "runs",
        "rows": [{"run_id": 2, "values": {"loss": 0.1, "_kept": True}}, {"run_id": 9, "values": {"loss": 9}}],
    }

    assert script_page.call(_APPLY_JS.source, update) == NO_UPDATE
    script_page.page.wait_for_function("window.dlGrids.runs.filtered === 1")

    grid = script_page.grid_state("runs")
    assert grid["rows"] == [_ROWS[0], {"run_id": 2, "loss": 0.1, "_kept": True}]
    assert grid["refreshed"] == [[2]]  # only the row whose lock is drawn from a field with no column


def test_a_replacement_redraws_every_cell(script_page: ScriptPage) -> None:
    script_page.grid("runs", _ROWS)

    script_page.call(_APPLY_JS.source, {"grid": "runs", "replace": _ROWS[:1], "rows": []})
    script_page.page.wait_for_function("window.dlGrids.runs.filtered === 1")

    assert script_page.grid_state("runs")["rows"] == _ROWS[:1]
    assert script_page.grid_state("runs")["refreshed"] == ["all"]


def test_updates_that_arrive_before_their_grid_wait_for_it_and_land_in_order(script_page: ScriptPage) -> None:
    script_page.grid("runs", _ROWS, columns=["loss"], ready=False)

    for loss in (0.3, 0.2, 0.1):
        script_page.call(
            _APPLY_JS.source, {"grid": "runs", "rows": [{"run_id": 1, "values": {"loss": loss}}]}
        )
    script_page.call(_APPLY_JS.source, {"grid": "gone", "rows": [{"run_id": 1, "values": {"loss": 9}}]})
    script_page.ready_grid("runs")
    script_page.page.wait_for_function("window.dlGrids.runs.filtered === 3")

    assert script_page.grid_state("runs")["rows"] == [{**_ROWS[0], "loss": 0.1}, _ROWS[1]]
