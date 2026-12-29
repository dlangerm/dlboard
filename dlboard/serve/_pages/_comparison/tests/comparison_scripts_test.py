"""A comparison page's script, `follow_fork.js`."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from urllib.parse import unquote

import pytest

from dlboard.conftest import NO_UPDATE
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
