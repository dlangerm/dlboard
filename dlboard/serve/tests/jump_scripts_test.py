"""The jump palette's scripts: `jump_shortcut.js`, `jump_select_first.js` and `jump_navigate.js`."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from dlboard.conftest import NO_UPDATE
from dlboard.serve._jump import _NAVIGATE_JS, _SELECT_FIRST_JS, _SHORTCUT_JS

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_OPENED = [("jump-modal", {"opened": True})]


@pytest.mark.parametrize(
    ("focused", "keys", "opened"),
    [
        ("body", "Control+k", True),
        ("body", "Meta+k", True),
        ("input", "Control+K", True),
        ("body", "/", True),
        ("input", "/", False),
        ("textarea", "/", False),
        ("body", "k", False),
        ("body", "Control+/", False),
    ],
)
def test_the_palette_opens_on_its_shortcut_unless_slash_is_typed_into_a_field(
    script_page: ScriptPage, focused: str, keys: str, opened: bool
) -> None:
    page = script_page.page
    page.set_content('<button data-dl-jump-modal="jump-modal">Jump</button><input><textarea></textarea>')
    script_page.load(_SHORTCUT_JS)
    page.focus(focused)

    page.keyboard.press(keys)

    assert script_page.set_props == (_OPENED if opened else [])


def test_the_palette_opens_on_a_click_inside_its_trigger(script_page: ScriptPage) -> None:
    script_page.page.set_content(
        '<button data-dl-jump-modal="jump-modal"><span>Jump</span></button><p>elsewhere</p>'
    )
    script_page.load(_SHORTCUT_JS)

    script_page.page.click("p")
    script_page.page.click("span")

    assert script_page.set_props == _OPENED


@pytest.mark.parametrize(
    ("path", "returned", "at"),
    [
        (None, NO_UPDATE, "/"),
        ("", NO_UPDATE, "/"),
        ("/", [False, None], "/"),
        ("/project/1", [False, None], "/project/1"),
    ],
)
def test_a_pick_is_gone_to_and_the_palette_closed_and_cleared(
    script_page: ScriptPage, path: str | None, returned: object, at: str
) -> None:
    assert script_page.call(_NAVIGATE_JS.source, path) == returned
    assert script_page.page.evaluate("location.pathname") == at
    assert script_page.pushes == ([] if at == "/" else [at])


_COMBOBOX = """([options, selected]) => {
    document.body.innerHTML = '<input id="search" aria-controls="options"><div id="options"></div>';
    window.dlArrowDowns = 0;
    const input = document.getElementById("search");
    input.addEventListener("keydown", (event) => { if (event.key === "ArrowDown") window.dlArrowDowns++; });
    input.focus();
    // The results are drawn a few frames after they arrive, as React draws them.
    let frames = 3;
    const draw = () => {
        if (--frames > 0) return requestAnimationFrame(draw);
        document.getElementById("options").innerHTML = Array.from(
            { length: options },
            (_, i) => `<div data-combobox-option ${i === 0 && selected ? "data-combobox-selected" : ""}></div>`,
        ).join("");
    };
    requestAnimationFrame(draw);
}"""


@pytest.mark.parametrize(
    ("results", "selected", "blurred", "taken"),
    [
        (["a", "b"], False, False, 1),
        (["a", "b"], True, False, 0),
        (["a"], False, True, 0),
        ([], False, False, 0),
        (None, False, False, 0),
    ],
)
def test_the_first_result_is_taken_once_drawn_unless_one_is_or_the_search_was_left(
    script_page: ScriptPage, results: list[str] | None, selected: bool, blurred: bool, taken: int
) -> None:
    page = script_page.page
    page.evaluate(_COMBOBOX, [len(results or []), selected])
    if blurred:
        page.evaluate("document.activeElement.blur()")

    script_page.call(_SELECT_FIRST_JS.source, results, "search")
    page.evaluate(
        "new Promise((drawn) => { let n = 10; const wait = () => (--n ? requestAnimationFrame(wait) : drawn()); wait(); })"
    )

    assert page.evaluate("window.dlArrowDowns") == taken
