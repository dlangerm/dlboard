"""The grids' scripts: the value functions of `grid_formatters.js` and the cell components of `grid_cell_components.js`."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from dlboard.models import PinColor
from dlboard.serve._grid import (
    CHOICE_RENDERER,
    EYE_RENDERER,
    GRID_CELL_COMPONENTS_JS,
    GRID_FORMATTERS_JS,
    KEY_PICKER_EDITOR,
    PINS_RENDERER,
    PINS_TOOLTIP,
    RUN_LINK_RENDERER,
    SLIDER_RENDERER,
)
from dlboard.serve._pages._pins._pin_view import PinCell

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_RED = PinCell(color=PinColor.RED, css="#f00", who=["me", "ann"], mine=True).model_dump(mode="json")
_BLUE = PinCell(color=PinColor.BLUE, css="#00f", who=["ann"], mine=False).model_dump(mode="json")
_COLORS = [
    {"color": color, "css": css} for color, css in [("red", "#f00"), ("blue", "#00f"), ("green", "#0f0")]
]


def _format(script_page: ScriptPage, name: str, params: dict[str, object]) -> object:
    script_page.load(GRID_FORMATTERS_JS)
    return script_page.page.evaluate(
        "([name, params]) => window.dashAgGridFunctions[name](params)", [name, params]
    )


@settings(max_examples=50, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(value=st.integers(-(10**6), 10**6) | st.floats(-1e6, 1e6, allow_nan=False) | st.floats(-1e-3, 1e-3))
@example(value=1e-4)
@example(value=2.0)
def test_a_number_is_shown_whole_or_to_three_decimals_or_four_significant_digits(
    script_page: ScriptPage, value: float
) -> None:
    shown = _format(script_page, "dlboardNumber", {"value": value})

    assert isinstance(shown, str)
    if float(value).is_integer():
        assert shown == str(int(value))
    elif abs(value) >= 1:
        assert len(shown.split(".")[1]) == 3
        assert float(shown) == pytest.approx(value, abs=5e-4)
    else:
        assert float(shown) == pytest.approx(value, rel=5e-4)


@pytest.mark.parametrize(
    ("name", "params", "shown"),
    [
        ("dlboardNumber", {"value": None}, ""),
        ("dlboardNumber", {"value": 1e-4}, "0.0001"),
        ("dlboardScore", {"value": 0.123456}, "0.1235"),
        ("dlboardScore", {"value": "12"}, "12.00"),
        ("dlboardScore", {"value": None}, ""),
        ("dlboardPinColors", {"value": None, "data": {"_pins": [_RED, _BLUE]}}, "red blue"),
        ("dlboardPinColors", {"value": None, "data": {}}, ""),
        ("dlboardCellTooltip", {"value": "a long name"}, "a long name"),
        ("dlboardCellTooltip", {"value": 0.5, "valueFormatted": "0.500"}, "0.500"),
        ("dlboardCellTooltip", {"value": "[run 1](/experiment/1?runs=1) and [b](c)"}, "run 1 and b"),
        ("dlboardCellTooltip", {"value": "![chart](/artifact/1)"}, None),
        ("dlboardCellTooltip", {"value": [_RED]}, None),
        ("dlboardCellTooltip", {"value": None}, None),
    ],
)
def test_a_cell_is_shown_and_its_tooltip_said_as_its_column_formats_it(
    script_page: ScriptPage, name: str, params: dict[str, object], shown: object
) -> None:
    assert _format(script_page, name, params) == shown


_RENDER = """([name, props]) => {
    window.dlRoot?.unmount();
    window.dlCalls = [];
    const record = (what) => (...args) => window.dlCalls.push([what, ...args]);
    const cell = document.createElement("div");
    document.body.replaceChildren(cell);
    window.dlEditor = React.createRef();
    const all = {
        ...props,
        node: { setDataValue: record("setDataValue") },
        column: { getColId: () => "col" },
        setData: record("setData"),
        stopEditing: record("stopEditing"),
        onValueChange: record("onValueChange"),
        ...(name === "DlboardKeyPicker" ? { ref: window.dlEditor } : {}),
    };
    window.dlRoot = ReactDOM.createRoot(cell);
    ReactDOM.flushSync(() =>
        window.dlRoot.render(React.createElement(window.dashAgGridComponentFunctions[name], all)),
    );
}"""


def _render(script_page: ScriptPage, name: str, **props: object) -> None:
    """Draw cell component `name` with `props`, its calls to the grid kept in `_calls`."""
    if not script_page.page.evaluate("'React' in window"):
        script_page.load_react()
        script_page.load(GRID_CELL_COMPONENTS_JS)
    script_page.page.evaluate(_RENDER, [name, props])


def _calls(script_page: ScriptPage) -> list[list[object]]:
    return script_page.page.evaluate("window.dlCalls")


def test_a_slider_starts_at_its_fallback_and_sets_where_it_is_moved_to(script_page: ScriptPage) -> None:
    _render(script_page, SLIDER_RENDERER, value=None, min=0, max=10, step=1, fallback=5)
    slider = script_page.page.locator("input[type=range]")

    slider.focus()
    script_page.page.keyboard.press("ArrowRight")

    assert slider.input_value() == "6"
    assert script_page.page.locator("span").text_content() == "6"
    assert _calls(script_page) == [["setDataValue", "col", 6]]


def test_a_choice_marks_the_current_one_and_sets_the_one_clicked(script_page: ScriptPage) -> None:
    _render(script_page, CHOICE_RENDERER, value=None, choices=["a", "b", "c"], fallback="b")
    page = script_page.page

    assert page.locator("[aria-checked=true]").all_text_contents() == ["b"]
    page.click("text=c")
    assert _calls(script_page) == [["setDataValue", "col", "c"]]


_KEYS = ["train/loss", "val/loss", "test/loss", "lr"]


@pytest.mark.parametrize(
    ("typed", "keys", "suggested", "chosen"),
    [
        ("loss", ["ArrowDown", "ArrowDown", "Enter"], ["train/loss", "val/loss", "test/loss"], "val/loss"),
        ("loss", ["ArrowUp", "Enter"], ["train/loss", "val/loss", "test/loss"], "test/loss"),
        ("loss", ["ArrowUp", "ArrowDown", "Enter"], ["train/loss", "val/loss", "test/loss"], "train/loss"),
        ("LR", ["ArrowDown", "Enter"], ["lr"], "lr"),
        ("lo", ["Enter"], ["train/loss", "val/loss", "test/loss"], None),
        ("new/key", ["ArrowDown", "Enter"], [], None),
    ],
)
def test_a_key_is_typed_or_picked_from_the_names_it_could_be(
    script_page: ScriptPage, typed: str, keys: list[str], suggested: list[str], chosen: str | None
) -> None:
    _render(script_page, KEY_PICKER_EDITOR, value=None, options=_KEYS)
    page = script_page.page

    page.locator("input").press_sequentially(typed)
    assert page.locator(".dl-key-picker-option").all_text_contents() == suggested
    assert page.locator(".dl-key-picker-empty").count() == (not suggested)
    for key in keys:
        page.keyboard.press(key)

    assert page.evaluate("window.dlEditor.current.getValue()") == (chosen or typed)
    assert (["stopEditing"] in _calls(script_page)) == bool(chosen)


def test_a_key_is_picked_with_the_mouse(script_page: ScriptPage) -> None:
    _render(script_page, KEY_PICKER_EDITOR, value="val", options=["train/loss", "val/loss"])

    script_page.page.click("text=val/loss")

    assert script_page.page.evaluate("window.dlEditor.current.getValue()") == "val/loss"
    assert _calls(script_page) == [["onValueChange", "val/loss"], ["stopEditing"]]


@pytest.mark.parametrize(
    ("drawn", "label", "action"), [(True, "Hide this run", "hide"), (None, "Show this run", "draw")]
)
def test_an_eye_asks_to_hide_a_drawn_run_and_draw_a_hidden_one(
    script_page: ScriptPage, drawn: bool | None, label: str, action: str
) -> None:
    _render(script_page, EYE_RENDERER, value=drawn, data={"run_id": 3})

    script_page.page.get_by_label(label).dispatch_event("click")  # an icon, drawn by the app's icon CSS

    assert _calls(script_page) == [["setData", {"action": action, "run_ids": [3]}]]


def test_a_run_link_names_the_run_and_goes_to_it_without_a_page_load(script_page: ScriptPage) -> None:
    data = {"_href": "/experiment/2?runs=3", "_experiment": "exp", "_tags": ["best", "old"], "_kept": True}
    _render(script_page, RUN_LINK_RENDERER, value="run 3", data=data)
    page = script_page.page
    page.evaluate("window.dlLoaded = true")

    link = page.locator("a")
    assert link.get_attribute("data-dl-hint") == "run 3 · exp · best · old"
    assert link.locator("span").all_text_contents() == ["", "best", "old", "exp"]
    assert link.get_by_label("Kept").count() == 1
    link.click()

    assert page.evaluate("[location.pathname + location.search, window.dlLoaded]") == [
        "/experiment/2?runs=3",
        True,
    ]


def test_pins_open_an_editor_that_toggles_yours_and_stays_open_as_its_cell_is_redrawn(
    script_page: ScriptPage,
) -> None:
    page = script_page.page
    _render(script_page, PINS_RENDERER, value=[_RED, _BLUE], data={"run_id": 1}, colors=_COLORS)
    assert page.locator(".dl-pins").get_attribute("aria-label") == "Pinned red, blue"

    page.locator(".dl-pins").dispatch_event("click")  # a pin, drawn by the app's icon CSS
    assert [page.get_by_label(f"Pin {c['color']}").get_attribute("aria-pressed") for c in _COLORS] == [
        "true",
        "false",
        "false",
    ]
    assert page.get_by_label("Pin blue").get_attribute("title") == "ann"
    page.get_by_label("Pin green").click()
    page.get_by_label("Pin red").click()
    assert _calls(script_page) == [
        ["setData", {"action": "pin", "color": "green", "run_ids": [1]}],
        ["setData", {"action": "unpin", "color": "red", "run_ids": [1]}],
    ]

    _render(
        script_page, PINS_RENDERER, value=[_BLUE], data={"run_id": 1}, colors=_COLORS
    )  # as the grid refreshes it
    page.locator(".dl-pin-editor").wait_for()
    page.keyboard.press("Escape")

    assert page.locator(".dl-pin-editor").count() == 0


@pytest.mark.parametrize(
    ("pins", "fill"), [([_RED], "rgb(255, 0, 0)"), ([], ""), ([_RED, _BLUE], "conic-gradient")]
)
def test_a_pin_is_filled_with_every_colour_the_run_is_pinned_in(
    script_page: ScriptPage, pins: list[dict[str, object]], fill: str
) -> None:
    _render(script_page, PINS_RENDERER, value=pins, data={"run_id": 1}, colors=_COLORS)

    style = script_page.page.locator(".dl-icon-pin").get_attribute("style") or ""

    assert fill in style if fill else not style
    assert script_page.page.locator(".dl-pin-ghost").count() == (not pins)


def test_a_pins_tooltip_says_who_pinned_the_run_in_each_colour(script_page: ScriptPage) -> None:
    _render(script_page, PINS_TOOLTIP, value=[_RED, _BLUE])

    assert script_page.page.locator(".dl-pins-tooltip-row").all_text_contents() == ["me, ann", "ann"]


def test_the_pins_columns_header_hint_is_shown_by_the_pins_tooltip_as_its_text(
    script_page: ScriptPage,
) -> None:
    """ag-grid draws a column's `headerTooltip` with the column's own `tooltipComponent`, handing it the hint's text."""
    _render(script_page, PINS_TOOLTIP, value="Pins: click a run's pin")

    assert script_page.page.locator(".dl-pins-tooltip").text_content() == "Pins: click a run's pin"
