"""`dom.js`: what a page's scripts ask of its elements."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_PAGE = '<section class="outer"><p id="inner">text</p></section>'


@pytest.mark.parametrize(
    ("target", "selector", "found"),
    [
        pytest.param("document.getElementById('inner')", "p", "inner", id="the target itself"),
        pytest.param("document.getElementById('inner')", ".outer", "SECTION", id="an element it is in"),
        pytest.param("document.getElementById('inner')", ".absent", None, id="no element it is in"),
        pytest.param("document.getElementById('inner').firstChild", ".outer", None, id="a text node"),
        pytest.param("document", "section", None, id="the document"),
        pytest.param("window", "section", None, id="the window"),
        pytest.param("null", "section", None, id="no target"),
    ],
)
def test_closest_is_the_matching_element_a_target_is_or_is_in(
    script_page: ScriptPage, target: str, selector: str, found: str | None
) -> None:
    script_page.page.evaluate("(html) => { document.body.innerHTML = html; }", _PAGE)

    element = script_page.page.evaluate(
        f"(selector) => {{ const found = window.dlDom.closest({target}, selector);"
        " return found && (found.id || found.tagName); }",
        selector,
    )

    assert element == found
