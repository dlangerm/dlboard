"""`sync_pins_url.js` writes the pinned-runs list's filters to the address, as `PinFilter` reads them back."""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard.conftest import NO_UPDATE
from dlboard.models import PinColor, UserId
from dlboard.serve._pages._pins import _pinned_runs as pinned_runs
from dlboard.serve._pages._pins._pinned_runs import PinFilter

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_IDS = st.integers(min_value=1, max_value=4)


class _Filter(NamedTuple):
    """What the list's inputs send the callback: each may be missing (`None`), as one not on the page yet is."""

    colors: list[PinColor] | None
    pinned_by: list[UserId] | None
    experiment: int | None
    q: str | None
    page: int | None


@settings(max_examples=50, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    sent=st.builds(
        _Filter,
        colors=st.none() | st.lists(st.sampled_from(PinColor), unique=True),
        pinned_by=st.none() | st.lists(_IDS, unique=True),
        experiment=st.none() | _IDS,
        q=st.none() | st.text(alphabet="a ,&=+%#", max_size=4),
        page=st.none() | st.integers(min_value=1, max_value=3),
    ),
    before=st.sampled_from(["", "?tab=pins", "?pins_q=old&pins_page=4&tab=pins"]),
)
def test_a_link_shows_the_list_it_was_made_from(script_page: ScriptPage, sent: _Filter, before: str) -> None:
    script_page.visit(before)

    assert script_page.call(pinned_runs._SYNC_URL, *sent) == NO_UPDATE

    shown = PinFilter(
        colors=frozenset(sent.colors or ()),
        pinned_by=frozenset(sent.pinned_by or ()),
        experiment=sent.experiment,
        q=sent.q or "",
        page=sent.page or 1,
    )
    assert PinFilter.from_query(script_page.query) == shown
    assert script_page.query.get("tab") == ("pins" if before else None)
