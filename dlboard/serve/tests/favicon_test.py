"""A page's tab shows dlboard's own mark, not Dash's default icon."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from dlboard.conftest import dispose_stores
from dlboard.plugins import BUILTIN_BACKEND, LOCAL_AUTH
from dlboard.plugins.data_stores import filesystem, sqlite
from dlboard.serve import app as build_app

if TYPE_CHECKING:
    import pytest
    from flask.testing import FlaskClient


def test_the_page_links_dlboards_icon_and_serves_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DLBOARD_SQLITE_LOCATION", str(tmp_path / "db.sqlite"))
    monkeypatch.setenv("DLBOARD_ARTIFACT_STORE_LOCATION", str(tmp_path / "artifacts"))
    app = build_app([sqlite, filesystem, *LOCAL_AUTH, *BUILTIN_BACKEND])
    try:
        client: FlaskClient = app.server.test_client()
        page = client.get("/").get_data(as_text=True)
        (href,) = re.findall(r'<link rel="icon" type="image/svg\+xml" href="([^"]+)">', page)
        icon = client.get(href)
    finally:
        dispose_stores(app)

    assert "_favicon.ico" not in page
    assert icon.data == (Path(__file__).parents[1] / "favicon.svg").read_bytes()
