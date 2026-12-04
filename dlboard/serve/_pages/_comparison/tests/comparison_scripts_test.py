"""A comparison page's scripts: `follow_fork.js` and `open_on_click.js`."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from urllib.parse import unquote

import pytest

from dlboard.conftest import NO_UPDATE
from dlboard.serve._pages._comparison._add_runs import _OPEN_ON_CLICK_JS
from dlboard.serve._pages._comparison._members import _FOLLOW_FORK_JS

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage


@pytest.mark.parametrize(
    ("held", "shown", "at"),
    [
        # Branched into the viewer's own: followed, the rest of the address kept.
        (7, 4, "/comparison/7?hidden=[1]&panels_page=2"),
        (4, 4, "/comparison/4?hidden=[1]&panels_page=2"),
        (None, 4, "/comparison/4?hidden=[1]&panels_page=2"),  # nothing held yet
        (7, None, "/comparison/4?hidden=[1]&panels_page=2"),  # an experiment's page: nothing to follow
    ],
)
def test_a_comparison_branched_into_the_viewers_own_is_gone_to(
    script_page: ScriptPage, held: int | None, shown: int | None, at: str
) -> None:
    script_page.page.evaluate("history.replaceState(null, '', '/comparison/4?hidden=[1]&panels_page=2')")
    page_json = json.dumps({"id": held}) if held is not None else None

    assert script_page.call(_FOLLOW_FORK_JS.source, page_json, shown) == NO_UPDATE

    assert unquote(script_page.page.evaluate("location.pathname + location.search")) == at
    followed = held not in {shown, None} and shown is not None
    assert [unquote(address) for address in script_page.pushes] == ([at] if followed else [])


@pytest.mark.parametrize(("clicks", "opened"), [(None, NO_UPDATE), (0, NO_UPDATE), (1, True), (5, True)])
def test_a_menu_item_opens_its_modal_once_clicked(
    script_page: ScriptPage, clicks: int | None, opened: object
) -> None:
    assert script_page.call(_OPEN_ON_CLICK_JS.source, clicks) == opened
