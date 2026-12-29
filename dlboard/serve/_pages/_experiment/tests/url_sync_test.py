"""
The experiment page's scripts that write its state to the address (`sync_compare_url.js`, `sync_view_url.js`): as the page
reads it back, other params left alone.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard.conftest import NO_UPDATE
from dlboard.serve._pages._experiment import _run_compare as run_compare
from dlboard.serve._pages._experiment import _views as views
from dlboard.serve._pages._experiment._run_compare import MAX_COMPARED_RUNS, CompareMode, CompareQuery

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage
    from dlboard.models import RunId

_ONE_PAGE = settings(max_examples=50, suppress_health_check=[HealthCheck.function_scoped_fixture])


class _Modal(NamedTuple):
    """What the modal's inputs send the callback."""

    opened: bool
    runs: list[RunId] | None
    mode: CompareMode
    search: str | None
    page: int | None


@_ONE_PAGE
@given(
    sent=st.builds(
        _Modal,
        opened=st.booleans(),
        runs=st.none()
        | st.lists(st.integers(min_value=1, max_value=9), unique=True, max_size=MAX_COMPARED_RUNS),
        mode=st.sampled_from(CompareMode),
        search=st.none() | st.text(alphabet="a ,&=+%#", max_size=4),
        page=st.none() | st.integers(min_value=1, max_value=3),
    ),
    before=st.sampled_from(["", "?view=2", "?compare=4,5&compare_q=old&compare_page=3&view=2"]),
)
def test_a_link_opens_the_comparison_it_was_made_from(
    script_page: ScriptPage, sent: _Modal, before: str
) -> None:
    script_page.visit(before)

    assert script_page.call(run_compare._SYNC_URL, *sent) == NO_UPDATE

    shown = CompareQuery(runs=sent.runs or [], mode=sent.mode, search=sent.search or "", page=sent.page or 1)
    assert CompareQuery.from_query(script_page.query) == (
        shown if sent.opened and sent.runs else CompareQuery()
    )
    assert script_page.query.get("view") == ("2" if before else None)


@_ONE_PAGE
@given(
    view=st.none() | st.integers(min_value=1, max_value=3),
    before=st.sampled_from(["", "?view=2", "?view=2&chart=a"]),
)
def test_a_branched_view_is_a_step_back_from_the_one_it_came_from(
    script_page: ScriptPage, view: int | None, before: str
) -> None:
    script_page.visit(before)
    steps: int = script_page.page.evaluate("history.length")
    was = script_page.query

    assert script_page.call(views._SYNC_VIEW_URL_JS.source, view) == NO_UPDATE

    assert script_page.query == {
        k: v for k, v in {**was, "view": view and str(view)}.items() if v is not None
    }
    moved = script_page.query.get("view") != was.get("view")
    assert script_page.page.evaluate("history.length") == steps + moved
