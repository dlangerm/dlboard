"""The project and admin pages' scripts that write their state to the address: as the page reads it back."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard.conftest import NO_UPDATE
from dlboard.serve._pages import _card_grid as card_grid
from dlboard.serve._pages import _dash_helpers as dash_helpers
from dlboard.serve._pages._card_grid import CardGrid, CardQuery

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_ONE_PAGE = settings(max_examples=50, suppress_health_check=[HealthCheck.function_scoped_fixture])


@_ONE_PAGE
@given(
    grid=st.sampled_from(CardGrid),
    sent=st.tuples(
        st.none() | st.text(alphabet="a ,&=+%#", max_size=4),
        st.none() | st.integers(min_value=1, max_value=3),
    ),
    other=st.sampled_from(CardGrid),
)
def test_a_link_shows_the_cards_it_was_made_from(
    script_page: ScriptPage, grid: CardGrid, sent: tuple[str | None, int | None], other: CardGrid
) -> None:
    q, page = sent
    script_page.visit(f"?{other}_q=old&{other}_page=4&tab=runs")
    untouched = CardQuery.of(other, script_page.query)

    assert script_page.call(card_grid._SYNC_URL_JS, q, page, grid.filter_id) == NO_UPDATE

    assert CardQuery.of(grid, script_page.query) == CardQuery(q=(q or "").strip(), page=page or 1)
    if other != grid:
        assert CardQuery.of(other, script_page.query) == untouched
    assert script_page.query["tab"] == "runs"


@_ONE_PAGE
@given(
    tab=st.none() | st.sampled_from(["", "runs", "a b&c"]), before=st.sampled_from(["", "?tab=old&exps_q=x"])
)
def test_a_link_opens_the_tab_it_was_made_from(script_page: ScriptPage, tab: str | None, before: str) -> None:
    script_page.visit(before)
    was = script_page.query

    assert script_page.call(dash_helpers._SYNC_TAB_URL_JS, tab) == NO_UPDATE

    assert script_page.query == ({**was, "tab": tab} if tab else was)
