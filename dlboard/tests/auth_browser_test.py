"""
Browser-driven: the signed-in UI of a deployment with `PASSWORD_AUTH` -- login, a project's Sharing
section, the Account page's API tokens, and the admin Users tab.

Its own app (no chart plugins -- see `dlboard/tests/conftest.py` for why only one app per process
may have them), served on a real socket so the request gate, session cookies, and Dash's
client-side callback-graph validation all run exactly as in production.
"""

from __future__ import annotations

import re
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest
import requests
from playwright.sync_api import expect
from structlog.testing import capture_logs
from werkzeug.serving import make_server

from dlboard import models
from dlboard._wire import WHOAMI_PATH
from dlboard.conftest import dispose_stores
from dlboard.plugins import BUILTIN_BACKEND, PASSWORD_AUTH
from dlboard.plugins.auth.password import create_or_reset_user
from dlboard.plugins.data_stores import filesystem, sqlite
from dlboard.serve import app as build_app
from dlboard.serve import get_system_data_store
from dlboard.serve._pages._account_page import CREATE_TOKEN_ID, NEW_TOKEN_ID, TOKEN_NAME_ID
from dlboard.serve._pages._experiment._page_model import BasicExperimentPage
from dlboard.serve._pages._onboarding import CREATE_FIRST_KEY_ID, FIRST_KEY_ID
from dlboard.serve._pages._project_members import ADD_BUTTON_ID, ADD_GRANTEE_ID

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Page

pytestmark = pytest.mark.browser

_PASSWORD = "correct horse battery"


class _Deployment:
    def __init__(self, url: str, store: models.DataStore[...]) -> None:
        self.url, self.store = url, store


@pytest.fixture(scope="module")
def deployment(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Deployment]:
    tmp_path = tmp_path_factory.mktemp("dlboard-auth-browser")
    monkeypatch = pytest.MonkeyPatch()
    for name, value in {
        "DLBOARD_SQLITE_LOCATION": str(tmp_path / "db.sqlite"),
        "DLBOARD_ARTIFACT_STORE_LOCATION": str(tmp_path / "artifacts"),
        "DLBOARD_SECRET_KEY": "test-secret-at-least-32-characters-long",
        "DLBOARD_SECURE_COOKIES": "false",
    }.items():
        monkeypatch.setenv(name, value)
    try:
        app = build_app([sqlite, filesystem, *PASSWORD_AUTH, *BUILTIN_BACKEND])
    finally:
        monkeypatch.undo()
    app.enable_dev_tools(dev_tools_hot_reload=False, dev_tools_ui=False)
    store = get_system_data_store(app)
    create_or_reset_user(store, "alice", _PASSWORD, admin=True)
    create_or_reset_user(store, "bob", _PASSWORD)
    server = make_server("127.0.0.1", 0, app.server)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield _Deployment(f"http://127.0.0.1:{server.server_port}", store)
    finally:
        server.shutdown()
        thread.join()
        dispose_stores(app)


def _sign_in(page: Page, deployment: _Deployment, username: str, path: str = "/") -> None:
    page.goto(f"{deployment.url}{path}")
    expect(page).to_have_url(re.compile(r"/login\?next="))
    page.fill("#username", username)
    page.fill("#password", _PASSWORD)
    page.click("button[type=submit]")
    expect(page).to_have_url(f"{deployment.url}{path}")


def _alices_project(store: models.DataStore[...], name: str) -> models.Project:
    alice = store.find_user("alice")
    assert alice is not None
    project = store.create_project(models.NewProject(name=name, description="", created_by=alice.id))
    store.set_project_grant(
        models.NewProjectGrant(project_id=project.id, user_id=alice.id, role=models.ProjectRole.OWNER)
    )
    return project


def test_an_owner_shares_a_project_and_the_member_sees_it_read_only(
    page: Page, deployment: _Deployment, console_errors: list[str]
) -> None:
    project = _alices_project(deployment.store, "shared-with-bob")
    _sign_in(page, deployment, "alice", f"/project/{project.id}?tab=sharing")

    page.fill(f"#{ADD_GRANTEE_ID}", "bob")
    page.click(f"#{ADD_BUTTON_ID}")
    expect(page.get_by_role("cell", name="bob", exact=True)).to_be_visible()

    # Leave alice's page first: it polls, and a callback sent after her cookie is gone is a 401 in the console.
    page.goto("about:blank")
    page.context.clear_cookies()
    _sign_in(page, deployment, "bob")
    expect(page.get_by_text("shared-with-bob")).to_be_visible()
    page.goto(f"{deployment.url}/project/{project.id}?tab=sharing")
    expect(page.get_by_role("cell", name="alice", exact=True)).to_be_visible()
    expect(page.locator(f"#{ADD_BUTTON_ID}")).to_have_count(0)  # a viewer can't manage members
    assert console_errors == []


def test_an_email_names_nobody_under_a_sign_in_that_cannot_vouch_for_one(
    page: Page, deployment: _Deployment, console_errors: list[str]
) -> None:
    """A password account has no email, so no invite to one would ever be taken up: none is made (#821)."""
    project = _alices_project(deployment.store, "no-invites-here")
    _sign_in(page, deployment, "alice", f"/project/{project.id}?tab=sharing")

    page.fill(f"#{ADD_GRANTEE_ID}", "carol@example.com")
    page.click(f"#{ADD_BUTTON_ID}")

    expect(page.get_by_text("No user named 'carol@example.com'", exact=False)).to_be_visible()
    assert deployment.store.list_project_invites([project.id]) == []
    assert console_errors == []


def test_a_project_nobody_shared_is_invisible(page: Page, deployment: _Deployment) -> None:
    project = _alices_project(deployment.store, "alice-only")
    _sign_in(page, deployment, "bob")

    expect(page.get_by_text("alice-only")).to_have_count(0)
    with capture_logs() as logged:
        page.goto(f"{deployment.url}/project/{project.id}")
        expect(page.get_by_text("doesn't exist, or you don't have access to it")).to_be_visible()
        page.wait_for_load_state("networkidle")
    # Nor does any of the page ask for it: a callback refused its project was an error logged on each call.
    assert [entry["event"] for entry in logged if entry["log_level"] == "error"] == []


def test_a_token_made_on_the_account_page_authenticates_a_script(
    page: Page, deployment: _Deployment, console_errors: list[str]
) -> None:
    _sign_in(page, deployment, "bob", "/account")

    page.fill(f"#{TOKEN_NAME_ID}", "laptop")
    page.click(f"#{CREATE_TOKEN_ID}")
    notice = page.locator(f"#{NEW_TOKEN_ID}")
    expect(notice).to_contain_text("export DLBOARD_API_KEY=dlb_")
    raw = re.search(r"dlb_\S+", notice.inner_text())
    assert raw is not None

    whoami = requests.get(
        f"{deployment.url}/{WHOAMI_PATH}", headers={"Authorization": f"Bearer {raw.group(0)}"}, timeout=5
    )
    assert whoami.json()["username"] == "bob"

    # Listed as it is made, not only once the page is loaded again (#672).
    expect(page.get_by_role("cell", name="laptop", exact=True)).to_be_visible()
    page.get_by_role("button", name="Revoke").click()
    # Revoking asks first: a token in use stops working at once.
    page.get_by_role("dialog").get_by_role("button", name="Revoke").click()
    expect(page.get_by_text("Revoked")).to_be_visible()
    revoked = requests.get(
        f"{deployment.url}/{WHOAMI_PATH}", headers={"Authorization": f"Bearer {raw.group(0)}"}, timeout=5
    )
    assert revoked.status_code == 401
    assert console_errors == []


def test_an_admin_disables_a_user_from_the_users_tab(
    page: Page, deployment: _Deployment, console_errors: list[str]
) -> None:
    create_or_reset_user(deployment.store, "carol", _PASSWORD)
    _sign_in(page, deployment, "alice", "/admin?tab=users")

    carol = page.get_by_role("row").filter(has_text="carol")
    carol.get_by_role("button", name="Disable").click()

    expect(page.get_by_role("row").filter(has_text="carol").get_by_text("Disabled")).to_be_visible()
    disabled = deployment.store.find_user("carol")
    assert disabled is not None
    assert disabled.disabled_at is not None
    assert console_errors == []


@pytest.mark.parametrize("has_projects", [False, True], ids=["empty", "with-projects"])
def test_a_newcomer_makes_their_first_api_key_from_the_home_page_in_one_click(
    page: Page, deployment: _Deployment, console_errors: list[str], has_projects: bool
) -> None:
    username = f"newcomer-{has_projects}"
    newcomer = create_or_reset_user(deployment.store, username, _PASSWORD)
    if has_projects:
        project = _alices_project(deployment.store, f"shared-with-{username}")
        deployment.store.set_project_grant(
            models.NewProjectGrant(project_id=project.id, user_id=newcomer.id, role=models.ProjectRole.VIEWER)
        )
    _sign_in(page, deployment, username)

    page.click(f"#{CREATE_FIRST_KEY_ID}")

    notice = page.locator(f"#{FIRST_KEY_ID}")
    expect(notice).to_contain_text("export DLBOARD_API_KEY=dlb_")
    raw = re.search(r"dlb_\S+", notice.inner_text())
    assert raw is not None
    whoami = requests.get(
        f"{deployment.url}/{WHOAMI_PATH}", headers={"Authorization": f"Bearer {raw.group(0)}"}, timeout=5
    )
    assert whoami.json()["username"] == username
    page.reload()
    expect(page.get_by_role("heading", name="Projects")).to_be_visible()
    expect(page.locator(f"#{CREATE_FIRST_KEY_ID}")).to_have_count(0)
    assert console_errors == []


def _open_bobs_view(
    page: Page, deployment: _Deployment, role: models.ProjectRole
) -> tuple[int, models.ExperimentId]:
    """Sign bob in, with `role` on a project of alice's, to a view of his own of its experiment: the project's id and the experiment's."""
    store = deployment.store
    bob = store.find_user("bob")
    assert bob is not None
    project = _alices_project(store, f"published-by-{role}-{time.monotonic_ns()}")
    store.set_project_grant(models.NewProjectGrant(project_id=project.id, user_id=bob.id, role=role))
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id, name="e"))
    view = store.create_view(
        BasicExperimentPage,
        models.NewPage[Any, Any](
            experiment_id=experiment.id,
            owner_id=bob.id,
            name="bob's",
            panels=[models.PanelInstance[Any, Any](name="losses")],
        ),
    )
    _sign_in(page, deployment, "bob", f"/experiment/{experiment.id}?view={view.id}")
    page.get_by_role("button", name="View actions").click()
    expect(page.get_by_role("menuitem", name="Rename this view…")).to_be_visible()
    return project.id, experiment.id


def test_an_editor_makes_a_view_of_theirs_the_shared_one_for_everyone(
    page: Page, deployment: _Deployment, console_errors: list[str]
) -> None:
    _project_id, experiment_id = _open_bobs_view(page, deployment, models.ProjectRole.EDITOR)

    page.get_by_role("menuitem", name="Make this the shared view…").click()
    page.get_by_role("button", name="Replace the shared view").click()
    expect(page.get_by_text("Shared view changed")).to_be_visible()

    page.goto("about:blank")
    page.context.clear_cookies()
    _sign_in(page, deployment, "alice", f"/experiment/{experiment_id}")
    expect(page.get_by_role("textbox", name="View", exact=True)).to_have_value("Shared view")
    expect(page.locator(".dl-panel-item-header")).to_contain_text("losses")
    assert console_errors == []


def test_an_editor_made_a_viewer_meanwhile_is_told_the_shared_view_did_not_change(
    page: Page, deployment: _Deployment, console_errors: list[str]
) -> None:
    project_id, experiment_id = _open_bobs_view(page, deployment, models.ProjectRole.EDITOR)
    page.get_by_role("menuitem", name="Make this the shared view…").click()
    bob = deployment.store.find_user("bob")
    assert bob is not None
    deployment.store.set_project_grant(
        models.NewProjectGrant(project_id=project_id, user_id=bob.id, role=models.ProjectRole.VIEWER)
    )

    page.get_by_role("button", name="Replace the shared view").click()

    expect(page.get_by_text("Only an editor of the project can change it.")).to_be_visible()
    shared = deployment.store.get_or_create_page(BasicExperimentPage, experiment_id=experiment_id)
    assert shared.panels == []
    assert console_errors == []
