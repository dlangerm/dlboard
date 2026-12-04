"""The retention section's script: `clear_preview.js`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from dlboard.plugins.retention._section import _CLEAR_PREVIEW_JS

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage


def test_a_changed_field_clears_the_preview_it_no_longer_describes(script_page: ScriptPage) -> None:
    assert script_page.call(_CLEAR_PREVIEW_JS.source, "project", "older_than", 30, "days") == ""
