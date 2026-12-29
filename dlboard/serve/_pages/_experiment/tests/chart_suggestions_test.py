"""Tests for the drawer that suggests charts."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import Mock

import pytest
from dash import html
from dash._utils import to_json
from hypothesis import given
from hypothesis import strategies as st

from dlboard.conftest import component_nodes
from dlboard.models import NewPage
from dlboard.models._view import ColumnKind
from dlboard.serve._pages._experiment import _chart_autogen as autogen
from dlboard.serve._pages._experiment import _chart_suggestions as suggestions
from dlboard.serve._pages._experiment import _page_edits as edits
from dlboard.serve._pages._experiment import _page_model as page_model
from dlboard.serve._pages._experiment._paging import Paging

if TYPE_CHECKING:
    from collections.abc import Callable

    from dlboard.models import ExperimentId, User
    from dlboard.plugins.data_stores.sqlite import SQLLiteStore


def _uncharted(total: int) -> list[autogen.Suggestion]:
    return [
        autogen.Suggestion(
            key=f"m{i:04}",
            kind=ColumnKind.METRIC,
            panel_name="p",
            metrics=(f"m{i:04}",),
        )
        for i in range(total)
    ]


def _view(page: int = 1) -> suggestions._View:
    return suggestions._View(filter_text=None, exclude=None, sort=None, page=page)


@pytest.mark.parametrize(
    ("total", "shown", "pager"),
    [
        (3, 3, None),
        (25, 25, None),
        (26, 25, "Page 1 of 2: 1-25 of 26"),
        (1200, 25, "Page 1 of 48: 1-25 of 1200"),
    ],
)
def test_the_drawer_mounts_one_page_of_suggestions_and_says_which_page_it_is(
    total: int, shown: int, pager: str | None
) -> None:
    """A row is a checkbox and a button, so the browser mounts one page of them however many metrics are uncharted."""
    page = suggestions._render_suggestions(suggestions._page(_uncharted(total), _view()))
    nodes = component_nodes(json.loads(cast("str", to_json(page))))

    texts = [
        n["props"]["children"]
        for n in nodes
        if n["type"] == "Text" and isinstance(n["props"]["children"], str)
    ]
    assert sum(n["type"] == "Checkbox" for n in nodes) == shown
    assert [t for t in texts if t.startswith("Page")] == ([pager] if pager else [])


def test_the_drawer_turns_pages_and_stops_at_the_last_one() -> None:
    listed = _uncharted(60)

    second = suggestions._page(listed, _view(page=2))
    assert (second.number, next(s.key for s in second.items)) == (2, "m0025")
    assert suggestions._page(listed, _view(page=9)).number == 3
    assert suggestions._page(listed, _view(page=0)).number == 1


@pytest.mark.parametrize(
    ("exclude", "left_out"),
    [
        pytest.param("", [], id="nothing-excluded"),
        pytest.param("m0001", ["m0001"], id="a-word-leaves-out-what-contains-it"),
        pytest.param("M0001, m0002", ["m0001", "m0002"], id="comma-separated-and-ignoring-case"),
        pytest.param("*1", ["m0001"], id="a-star-matches-a-run-of-the-whole-name"),
        pytest.param("p", [f"m{i:04}" for i in range(10)], id="a-word-matches-the-panel-too"),
    ],
)
def test_the_exclude_patterns_leave_out_what_they_match(exclude: str, left_out: list[str]) -> None:
    listed = _uncharted(10)
    kept = autogen.matching(listed, text="", exclude=exclude)

    assert [s.key for s in kept] == [s.key for s in listed if s.key not in left_out]


_PICKABLE = st.lists(st.sampled_from([s.selection_value for s in _uncharted(12)]), unique=True)


@given(ticked=_PICKABLE, text=st.sampled_from(["", "m000", "1", "p", "nothing"]))
def test_the_button_adds_what_is_ticked_or_with_none_ticked_all_the_filter_leaves(
    ticked: list[str], text: str
) -> None:
    """What was ticked is added whatever the filter says by then; and a tick that is gone from the list adds nothing else."""
    listed = _uncharted(10)  # so the last two that may be ticked were charted since
    drawer = suggestions._Drawer(
        **_view().model_dump() | {"filter_text": text},
        delimiter=None,
        mode=None,
        scope=None,
        selected=ticked,
        page_json="{}",
    )

    added = {s.selection_value for s in suggestions._to_add(drawer, listed)}

    left = {s.selection_value for s in listed if text in s.key or text in s.panel_name}
    assert added == (set(ticked) & {s.selection_value for s in listed} if ticked else left)


def test_charts_added_from_a_page_that_is_behind_join_what_is_there_and_are_not_added_twice(
    store: SQLLiteStore,
    experiment_id: ExperimentId,
    sign_in_as: Callable[[str], User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A button pressed again before the page it changed arrives sends the page as it was: here, an empty one."""
    owner = sign_in_as("admin")
    monkeypatch.setattr(edits, "render_panel_area", Mock(return_value=html.Div()))
    monkeypatch.setattr(edits, "get_data_store", lambda: store)
    monkeypatch.setattr(suggestions, "get_data_store", lambda: store)
    view = store.create_view(
        page_model.BasicExperimentPage,
        NewPage[Any, Any](experiment_id=experiment_id, owner_id=owner.id, name="mine"),
    )
    first, second = _uncharted(2)

    for chosen in ([first], [second], [second]):
        suggestions._add_charts(view.model_dump_json(), Paging().model_dump_json(), chosen)

    saved = store.get_view(page_model.BasicExperimentPage, view.id)
    assert saved is not None
    [panel] = saved.panels
    assert [chart.parameters["metrics"] for chart in panel.charts] == [["m0000"], ["m0001"]]
