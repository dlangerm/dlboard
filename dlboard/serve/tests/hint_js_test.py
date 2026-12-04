"""`hint.js`: the page's one floating hint, shown over whatever marked element is hovered or focused."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard.serve._tooltip import HINT_JS, hint_attributes

if TYPE_CHECKING:
    from collections.abc import Callable

    from playwright.sync_api import Page

    from dlboard.conftest import ScriptPage

_SHELL_CSS = Path(HINT_JS).with_name("_shell.css")
_WINDOW = {"width": 800, "height": 600}
_EDGE = 4
_GAP = 8
_PIXEL = 1 / 32  # how near a laid-out position is to the one asked for: layout snaps to 1/64 of a pixel


def _mark(script_page: ScriptPage, label: str, left: int, top: int) -> None:
    """A 40x20 button at (`left`, `top`) whose hint is `label`, shown with no delay."""
    script_page.page.reload()  # a page of its own, so each example loads `hint.js` once
    script_page.page.set_viewport_size(_WINDOW)
    script_page.page.add_style_tag(path=_SHELL_CSS)
    script_page.load(HINT_JS)
    script_page.page.evaluate(
        """([marks, left, top]) => {
            const button = document.createElement("button");
            Object.assign(button.style, { position: "fixed", left: `${left}px`, top: `${top}px`, width: "40px", height: "20px" });
            for (const [name, value] of Object.entries(marks)) button.setAttribute(name, value);
            document.body.replaceChildren(button);
        }""",
        [hint_attributes(label, open_delay_ms=0), left, top],
    )


@settings(max_examples=30, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    label=st.text(alphabet="ab ", min_size=1, max_size=60).filter(str.strip),
    left=st.integers(min_value=0, max_value=_WINDOW["width"] - 40),
    top=st.integers(min_value=0, max_value=_WINDOW["height"] - 20),
)
def test_a_hovered_hint_is_said_over_its_target_and_inside_the_window(
    script_page: ScriptPage, label: str, left: int, top: int
) -> None:
    _mark(script_page, label, left, top)

    script_page.page.hover("button")

    bubble = script_page.page.locator("[role=tooltip]")
    bubble.wait_for()
    box = bubble.bounding_box()
    assert box is not None
    assert bubble.text_content() == label
    assert _EDGE - _PIXEL <= box["x"] <= box["x"] + box["width"] <= _WINDOW["width"] - _EDGE + _PIXEL
    below = top - box["height"] - _GAP < _EDGE
    assert box["y"] == pytest.approx(top + 20 + _GAP if below else top - box["height"] - _GAP, abs=_PIXEL)
    arrow: str = script_page.page.evaluate(
        "getComputedStyle(document.querySelector('[role=tooltip]')).getPropertyValue('--dl-hint-arrow')"
    )
    assert float(arrow.removesuffix("px")) == pytest.approx(left + 20 - box["x"], abs=_PIXEL)


def _hover(page: Page) -> None:
    page.hover("button")


_SHOWN_THEN_GONE_BY: dict[str, tuple[Callable[[Page], object], Callable[[Page], object]]] = {
    "left": (_hover, lambda page: page.mouse.move(700, 500)),
    "clicked": (_hover, lambda page: page.mouse.down()),
    "scrolled": (_hover, lambda page: page.evaluate("document.dispatchEvent(new Event('scroll'))")),
    "blurred": (lambda page: page.focus("button"), lambda page: page.locator("button").blur()),
}


@pytest.mark.parametrize(("show", "leave"), _SHOWN_THEN_GONE_BY.values(), ids=_SHOWN_THEN_GONE_BY.keys())
def test_a_hint_goes_once_its_target_is_left_clicked_scrolled_or_blurred(
    script_page: ScriptPage, show: Callable[[Page], object], leave: Callable[[Page], object]
) -> None:
    _mark(script_page, "label", 300, 300)
    page = script_page.page
    show(page)
    page.locator("[role=tooltip]").wait_for()

    leave(page)

    assert page.locator("[role=tooltip]").is_hidden()


def test_a_hint_left_before_its_delay_is_never_shown(script_page: ScriptPage) -> None:
    _mark(script_page, "label", 300, 300)
    page = script_page.page
    page.evaluate("document.querySelector('button').dataset.dlHintDelay = '300'")

    page.hover("button")
    page.mouse.move(700, 500)
    page.wait_for_timeout(400)

    assert not page.locator("[role=tooltip]").is_visible()
