"""
Browser-driven: a deployment with `OIDC_AUTH`, signing people in through a fake identity provider that approves at once.

The browser follows the whole flow (`/login`, the provider's `/authorize`, `/oidc/callback`), so the request gate, the
session cookie and the Sharing tab all run as in production.
"""

from __future__ import annotations

import re
import threading
from typing import TYPE_CHECKING, NamedTuple

import pytest
from playwright.sync_api import expect
from werkzeug.serving import make_server

from dlboard import models
from dlboard.conftest import dispose_stores
from dlboard.plugins import BUILTIN_BACKEND, OIDC_AUTH
from dlboard.plugins.data_stores import filesystem, sqlite
from dlboard.serve import app as build_app
from dlboard.serve import get_system_data_store
from dlboard.serve._pages._project_members import ADD_BUTTON_ID, ADD_GRANTEE_ID
from dlboard.tests.conftest import FakeProvider, deployment_settings, serving

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Page

pytestmark = pytest.mark.browser


class _Deployment(NamedTuple):
    url: str
    store: models.DataStore[...]
    provider: FakeProvider


@pytest.fixture
def deployment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Deployment]:
    with serving() as provider:
        for name, value in {
            **deployment_settings(provider),
            "DLBOARD_SQLITE_LOCATION": str(tmp_path / "db.sqlite"),
            "DLBOARD_ARTIFACT_STORE_LOCATION": str(tmp_path / "artifacts"),
        }.items():
            monkeypatch.setenv(name, value)
        app = build_app([sqlite, filesystem, *OIDC_AUTH, *BUILTIN_BACKEND])
        app.enable_dev_tools(dev_tools_hot_reload=False, dev_tools_ui=False)
        server = make_server("127.0.0.1", 0, app.server, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield _Deployment(f"http://127.0.0.1:{server.server_port}", get_system_data_store(app), provider)
        finally:
            server.shutdown()
            thread.join()
            dispose_stores(app)


def _sign_in(page: Page, deployment: _Deployment, path: str = "/") -> None:
    """Open `path` signed out: the provider approves the sign-in at once, and the browser comes back to it."""
    page.goto(f"{deployment.url}{path}")
    expect(page).to_have_url(f"{deployment.url}{path}")


def _share(page: Page, grantee: str) -> None:
    page.fill(f"#{ADD_GRANTEE_ID}", grantee)
    page.click(f"#{ADD_BUTTON_ID}")


def test_an_invite_by_email_shares_a_project_with_someone_before_they_ever_signed_in(
    page: Page, deployment: _Deployment, console_errors: list[str]
) -> None:
    """#821: alice invites carol's address; carol's first sign-in, with it verified, finds the project shared with her."""
    _sign_in(page, deployment)
    alice = deployment.store.find_user("alice")
    assert alice is not None
    project = deployment.store.create_project(models.NewProject(name="shared-early", description=""))
    deployment.store.set_project_grant(
        models.NewProjectGrant(project_id=project.id, user_id=alice.id, role=models.ProjectRole.OWNER)
    )
    page.goto(f"{deployment.url}/project/{project.id}?tab=sharing")

    _share(page, "Carol@Example.com")
    expect(page.get_by_text("carol@example.com", exact=True)).to_be_visible()
    expect(page.get_by_text(re.compile(r"^Invited, until "))).to_be_visible()
    _share(page, "dave@example.com")
    expect(page.get_by_text("dave@example.com", exact=True)).to_be_visible()
    page.get_by_role("button", name="Withdraw the invite").last.click()
    expect(page.get_by_text("dave@example.com", exact=True)).to_have_count(0)

    # Leave alice's page first: it polls, and a callback sent after her cookie is gone is a 401 in the console.
    page.goto("about:blank")
    page.context.clear_cookies()
    deployment.provider.claims = {
        "sub": "00u-carol",
        "preferred_username": "carol",
        "email": "carol@example.com",
    }
    _sign_in(page, deployment)
    expect(page.get_by_text("shared-early")).to_be_visible()
    assert [i.email for i in deployment.store.list_project_invites([project.id])] == []
    assert console_errors == []
