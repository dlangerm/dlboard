"""`_chart_tooltip.js`: a chart's hover tooltip kept inside the window, turned to the hovered point's other side."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard.plugins.charts._chart_tooltip import TOOLTIP_OFFSET

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_SCRIPT = Path(__file__).parents[1] / "_chart_tooltip.js"
_WINDOW = {"width": 800, "height": 600}
_EDGE = 4


def _hover(script_page: ScriptPage, point: tuple[int, int], size: tuple[int, int]) -> tuple[float, float]:
    """
    Where a tooltip of `size` ends up, placed as Recharts places it: `TOOLTIP_OFFSET` right of and below `point`.

    A chart with its cursor at `point` and a tooltip that Recharts then moves there, the way it does: by its style.
    """
    script_page.page.evaluate(
        """([[x, y], [width, height], offset]) => {
            const chart = document.createElement("div");
            chart.className = "recharts-wrapper";
            chart.innerHTML =
                `<div class="recharts-tooltip-cursor" style="position: fixed; left: ${x}px; top: 0; width: 0; height: 1px"></div>` +
                `<div class="recharts-tooltip-wrapper" style="position: fixed; left: 0; top: 0; width: ${width}px; height: ${height}px"></div>`;
            document.body.replaceChildren(chart);
            chart.lastElementChild.style.transform = `translate(${x + offset}px, ${y + offset}px)`;
        }""",
        [point, size, TOOLTIP_OFFSET],
    )
    box = script_page.page.locator(".recharts-tooltip-wrapper").bounding_box()
    assert box is not None
    return box["x"], box["y"]


@settings(max_examples=60, suppress_health_check=[HealthCheck.function_scoped_fixture])  # one page, reloaded
@given(
    x=st.integers(0, _WINDOW["width"]),
    y=st.integers(0, _WINDOW["height"]),
    width=st.integers(50, 400),
    height=st.integers(20, 300),
)
def test_a_tooltip_stays_in_the_window_on_whichever_side_of_the_point_it_fits(
    script_page: ScriptPage, x: int, y: int, width: int, height: int
) -> None:
    script_page.reload()  # a page of its own, so each example loads the script once
    script_page.page.set_viewport_size(_WINDOW)
    script_page.load(_SCRIPT)

    left, top = _hover(script_page, (x, y), (width, height))

    right_of_point = x + TOOLTIP_OFFSET
    left_of_point = x - TOOLTIP_OFFSET - width
    if right_of_point + width <= _WINDOW["width"] - _EDGE:
        assert left == right_of_point
    elif left_of_point >= _EDGE:
        assert left == left_of_point
    else:
        assert left == _WINDOW["width"] - _EDGE - width
    assert top == min(y + TOOLTIP_OFFSET, _WINDOW["height"] - _EDGE - height)
