"""Scripts any page uses: `navigate.js`, `open_on_click.js`, `once_typing_pauses.js` and `experiment_search.js`."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import unquote

import pytest

from dlboard.conftest import NO_UPDATE, dom_id
from dlboard.serve._pages._dash_helpers import _NAVIGATE_JS, _OPEN_ON_CLICK_JS, ONCE_TYPING_PAUSES_JS
from dlboard.serve._pages._experiment_picker import _SEARCH_JS

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage


@pytest.mark.parametrize(
    ("destination", "at"), [(None, "/"), ("", "/"), ("/comparison/4?hidden=[1]", "/comparison/4?hidden=[1]")]
)
def test_a_stored_address_is_gone_to_as_an_in_app_link_goes(
    script_page: ScriptPage, destination: str | None, at: str
) -> None:
    steps: int = script_page.page.evaluate("history.length")

    assert script_page.call(_NAVIGATE_JS.source, destination) == NO_UPDATE

    went: list[str] = [] if at == "/" else [at]  # a step of its own, announced to the router
    assert [unquote(address) for address in script_page.pushes] == went
    assert unquote(script_page.page.evaluate("location.pathname + location.search")) == at
    assert script_page.page.evaluate("history.length") == steps + len(went)


@pytest.mark.parametrize("opened", [True, False])
@pytest.mark.parametrize("clicks", [None, 0, 1, 5])
def test_a_button_opens_or_closes_its_dialog_once_clicked(
    script_page: ScriptPage, clicks: int | None, opened: bool
) -> None:
    assert script_page.call(_OPEN_ON_CLICK_JS.bind(opened), clicks) == (opened if clicks else NO_UPDATE)


_FIELD = {"type": "field", "is": "NumberInput"}


@pytest.mark.parametrize(
    ("changed", "waits"),
    [
        (["TextInput"], True),
        ([dom_id(_FIELD)], True),  # a pattern-matched one
        (["Select"], False),
        (["NumberInput", "TextInput"], False),  # a form just built
        ([], False),
    ],
)
def test_typing_is_answered_once_it_pauses_and_any_other_change_at_once(
    script_page: ScriptPage, changed: list[str], waits: bool
) -> None:
    script_page.page.evaluate("window.dash_component_api = { getLayout: (id) => ({ type: id.is ?? id }) }")

    asked = script_page.page.evaluate("Date.now()")
    answered = script_page.call(
        ONCE_TYPING_PAUSES_JS.bind(pause := 500),
        "a",
        "b",
        triggered=dict.fromkeys(f"{field}.value" for field in changed),
    )

    assert isinstance(answered, int)
    assert (answered - asked >= pause) == waits


_OPTIONS = [{"value": "3", "label": "baseline"}, {"value": "4", "label": "sweep"}]


@pytest.mark.parametrize(
    ("search", "picked", "asked", "searched"),
    [
        ("baseline", "3", None, NO_UPDATE),  # the picker showing its value's label: nobody searched
        ("swe", "3", None, "swe"),
        ("swe", "3", "swe", NO_UPDATE),  # asked already
        ("", None, None, NO_UPDATE),  # empty from the start
        (None, None, None, NO_UPDATE),
        ("", None, "swe", ""),  # cleared: the newest again
        ("sweep", "3", "swe", "sweep"),
    ],
)
def test_only_what_someone_typed_is_searched_for(
    script_page: ScriptPage, search: str | None, picked: str | None, asked: str | None, searched: object
) -> None:
    assert script_page.call(_SEARCH_JS.source, search, picked, _OPTIONS, asked) == searched
