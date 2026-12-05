"""The pins' scripts above and in a run list: `apply_pin_filter.js`, `pin_notice_compare.js` and `unpin_colors.js`."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard.conftest import NO_UPDATE
from dlboard.models import PinColor
from dlboard.serve._pages._pins import _pin_filter
from dlboard.serve._pages._pins._pin_filter import _APPLY_PIN_FILTER_JS
from dlboard.serve._pages._pins._pin_view import PinCell
from dlboard.serve._pages._run_list import RunAction, RunActionRequest

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_PINS = Path(_pin_filter.__file__).parent
_COLORS = st.lists(st.sampled_from(PinColor), unique=True, max_size=3)


@settings(max_examples=30, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(before=_COLORS, colors=_COLORS)
def test_the_chips_filter_the_pins_column_and_leave_the_other_filters_be(
    script_page: ScriptPage, before: list[PinColor], colors: list[PinColor]
) -> None:
    script_page.grid("runs", [])
    others = {"name": {"filterType": "text", "type": "contains", "filter": "a"}}
    script_page.call(_APPLY_PIN_FILTER_JS.source, before, "runs")
    script_page.page.evaluate("(others) => Object.assign(window.dlGrids.runs.filterModel, others)", others)

    assert script_page.call(_APPLY_PIN_FILTER_JS.source, colors, "runs") == NO_UPDATE

    pins = [{"filterType": "text", "type": "contains", "filter": color} for color in colors]
    expected = {
        **others,
        **({"_pins": {"filterType": "text", "operator": "OR", "conditions": pins}} if colors else {}),
    }
    assert script_page.grid_state("runs")["filterModel"] == expected


def test_the_chips_leave_a_grid_not_yet_there_alone(script_page: ScriptPage) -> None:
    script_page.grid("runs", [], ready=False)

    assert script_page.call(_APPLY_PIN_FILTER_JS.source, ["red"], "runs") == NO_UPDATE
    assert script_page.grid_state("runs")["filterModel"] == {}


def test_a_notice_compares_the_runs_pinned_in_its_colour(script_page: ScriptPage) -> None:
    script_page.page.set_content(
        '<div role="alert"><button data-dl-compare-pins="red" data-dl-request-store="requests"><span>Compare</span>'
        "</button></div><button>elsewhere</button>"
    )
    script_page.load(_PINS / "pin_notice_compare.js")

    script_page.page.click("text=elsewhere")
    script_page.page.click("text=Compare")

    [(store, props)] = script_page.set_props
    request = RunActionRequest.model_validate(props["data"])
    assert (store, request.action, request.color, request.run_ids) == (
        "requests",
        RunAction.COMPARE_PINS,
        PinColor.RED,
        frozenset(),
    )


def _pin(color: PinColor, *, mine: bool) -> dict[str, object]:
    """A run's pin of `color`, as a grid cell is sent it."""
    return PinCell(color=color, css="#000", who=["someone"], mine=mine).model_dump(mode="json")


@pytest.mark.parametrize(
    ("selected", "offered"),
    [
        (
            [{"run_id": 1, "_pins": [_pin(PinColor.RED, mine=True), _pin(PinColor.BLUE, mine=False)]}],
            {"red": "flex"},
        ),
        (
            [
                {"run_id": 1, "_pins": [_pin(PinColor.RED, mine=True)]},
                {"run_id": 2, "_pins": [_pin(PinColor.GREEN, mine=True)]},
            ],
            {"red": "flex", "green": "flex"},
        ),
        ([{"run_id": 1, "_pins": [_pin(PinColor.BLUE, mine=False)]}, {"run_id": 2}], {"none": "block"}),
        ({"ids": [1]}, {}),
        (None, {}),
    ],
)
def test_unpin_offers_the_colours_you_hold_on_a_selected_run_and_says_when_there_are_none(
    script_page: ScriptPage, selected: object, offered: dict[str, str]
) -> None:
    script_page.load(_PINS / "unpin_colors.js")
    script_page.page.evaluate("document.documentElement.style.setProperty('--dl-unpin-yellow', 'flex')")

    script_page.page.evaluate("(selected) => window.dlSetUnpinColors(selected)", selected)

    said = script_page.page.evaluate(
        "Object.fromEntries([...document.documentElement.style].map((n) => [n, document.documentElement.style.getPropertyValue(n)]))"
    )
    assert said == {f"--dl-unpin-{color}": display for color, display in offered.items()}
