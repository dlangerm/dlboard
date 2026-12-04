"""`url.js`: how a page's scripts write its address."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote, urlencode

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_NAMES = st.sampled_from(["a", "b", "c"])
_VALUES = st.text(alphabet="x ,&=+%", min_size=1, max_size=3)


@settings(
    max_examples=50, suppress_health_check=[HealthCheck.function_scoped_fixture]
)  # one page, reset each
@given(
    before=st.dictionaries(_NAMES, _VALUES, max_size=3),
    params=st.dictionaries(_NAMES, st.none() | st.just("") | _VALUES, max_size=3),
    push=st.booleans(),
)
def test_write_sets_what_has_a_value_and_removes_what_has_none(
    script_page: ScriptPage,
    before: dict[str, str],
    params: dict[str, str | None],
    push: bool,
) -> None:
    script_page.visit(f"?{urlencode(before, quote_via=quote)}")  # `%20`, not the `+` the page writes
    steps: int = script_page.page.evaluate("history.length")

    script_page.page.evaluate("([params, push]) => window.dlUrl.write(params, { push })", [params, push])

    written = {name: value for name, value in {**before, **params}.items() if value}
    assert script_page.query == written
    # A step back of its own only when asked for one, and only when the params changed: not for another spelling.
    assert script_page.page.evaluate("history.length") == steps + (push and written != before)


def test_go_is_a_step_forward_that_the_router_is_told_of(script_page: ScriptPage) -> None:
    steps: int = script_page.page.evaluate("history.length")

    script_page.page.evaluate("window.dlUrl.go('/elsewhere?a=1')")

    assert script_page.pushes == ["/elsewhere?a=1"]
    assert script_page.page.evaluate("history.length") == steps + 1
