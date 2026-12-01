"""
End-to-end: a deployment that signs people in with an OpenID Connect provider itself (`dlboard.plugins.OIDC_AUTH`, #882).

A fake provider serves its configuration, keys and token endpoint over real HTTP, so the whole flow runs: a signed-out
browser is sent to it, comes back with a code, and the ID token that code is redeemed for is checked before anyone is
signed in.
"""

from __future__ import annotations

from contextlib import contextmanager
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import parse_qs, urlsplit

import pendulum
import pytest
from pydantic import ValidationError

from dlboard import models
from dlboard._wire import WHOAMI_PATH
from dlboard.conftest import dispose_stores, run_task
from dlboard.plugins import BUILTIN_BACKEND, OIDC_AUTH
from dlboard.plugins.auth.oidc import _OidcTask
from dlboard.plugins.data_stores import filesystem, sqlite
from dlboard.serve import SQLStoreBase, get_system_data_store, mint_api_token
from dlboard.serve import app as build_app
from dlboard.serve._backend._app_slot import DASH_APP_EXTENSION
from dlboard.tests.conftest import (
    CLIENT_ID,
    FakeProvider,
    Signer,
    deployment_settings,
    serving,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator
    from pathlib import Path

    from dash import Dash
    from flask.testing import FlaskClient
    from werkzeug.test import TestResponse

    from dlboard.conftest import Clock

_HTML = {"Accept": "text/html"}


@pytest.fixture
def provider() -> Iterator[FakeProvider]:
    with serving() as fake:
        yield fake


def _settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: FakeProvider) -> None:
    for name, value in {
        **deployment_settings(provider),
        "DLBOARD_SQLITE_LOCATION": str(tmp_path / "db.sqlite"),
        "DLBOARD_ARTIFACT_STORE_LOCATION": str(tmp_path / "artifacts"),
        "DLBOARD_ADMIN_GROUPS": "ops",
    }.items():
        monkeypatch.setenv(name, value)


@contextmanager
def _serving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: FakeProvider
) -> Generator[FlaskClient]:
    _settings(tmp_path, monkeypatch, provider)
    app = build_app([sqlite, filesystem, *OIDC_AUTH, *BUILTIN_BACKEND])
    try:
        yield app.server.test_client()
    finally:
        dispose_stores(app)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: FakeProvider) -> Iterator[FlaskClient]:
    with _serving(tmp_path, monkeypatch, provider) as serving:
        yield serving


def _sign_in(client: FlaskClient, provider: FakeProvider, path: str = "/") -> TestResponse:
    """Open `path` signed out, follow it to the provider, approve the sign-in there, and come back with its code."""
    to_login = client.get(path, headers=_HTML)
    assert to_login.status_code == HTTPStatus.FOUND
    to_provider = client.get(to_login.location)
    assert to_provider.status_code == HTTPStatus.FOUND
    asked = _asked(to_provider.location)
    assert to_provider.location.startswith(f"{provider.url}/authorize?")
    assert (asked["client_id"], asked["response_type"], asked["code_challenge_method"]) == (
        CLIENT_ID,
        "code",
        "S256",
    )
    assert asked["scope"].split() == [
        "openid",
        "profile",
        "email",
        *(["offline_access"] if provider.renews else []),
    ]
    code = f"code-{len(provider.approved)}"
    provider.approved[code] = (asked["nonce"], asked["code_challenge"])
    return client.get(f"{urlsplit(asked['redirect_uri']).path}?code={code}&state={asked['state']}")


def _asked(url: str) -> dict[str, str]:
    """What `url` asks the provider, by parameter."""
    return {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}


def _whoami(client: FlaskClient) -> TestResponse:
    return client.get(f"/{WHOAMI_PATH}")


def test_a_person_signs_in_at_the_provider_and_comes_back_where_they_were(
    client: FlaskClient, provider: FakeProvider
) -> None:
    """A group in `DLBOARD_ADMIN_GROUPS` makes them an admin, as with any identity provider that has groups."""
    back = _sign_in(client, provider, "/project/7?tab=runs")

    assert (back.status_code, back.location) == (HTTPStatus.FOUND, "/project/7?tab=runs")
    assert _whoami(client).get_json()["username"] == "alice"
    user = get_system_data_store(client.application.extensions[DASH_APP_EXTENSION]).find_user("alice")
    assert user is not None
    assert (user.issuer, user.subject, user.email, user.groups) == (
        provider.url,
        "00u-alice",
        "alice@example.com",
        ["ml", "ops"],
    )
    assert models.Scope.ALL in user.scopes


@pytest.mark.parametrize(
    ("claims", "signer"),
    [
        pytest.param({}, Signer.STRANGER, id="signed-by-a-key-the-provider-does-not-publish"),
        pytest.param({}, Signer.CLIENT_SECRET, id="signed-with-the-client-secret"),
        pytest.param({}, Signer.NOBODY, id="not-signed-at-all"),
        pytest.param({"aud": "another-client"}, Signer.PROVIDER, id="issued-to-another-client"),
        pytest.param(
            {"aud": [CLIENT_ID, "another-client"]}, Signer.PROVIDER, id="shared-with-another-client"
        ),
        pytest.param({"iss": "https://another-issuer.example"}, Signer.PROVIDER, id="from-another-issuer"),
        pytest.param({"exp": pendulum.now("UTC").int_timestamp - 3600}, Signer.PROVIDER, id="expired"),
        pytest.param({"nonce": "another-sign-in"}, Signer.PROVIDER, id="issued-for-another-sign-in"),
        pytest.param({"sub": None}, Signer.PROVIDER, id="naming-no-one"),
    ],
)
def test_no_one_is_signed_in_by_an_id_token_that_does_not_check_out(
    client: FlaskClient, provider: FakeProvider, claims: dict[str, object], signer: Signer
) -> None:
    provider.claims, provider.signer = claims, signer

    assert _sign_in(client, provider).status_code == HTTPStatus.BAD_REQUEST
    assert _whoami(client).status_code == HTTPStatus.UNAUTHORIZED


def test_a_callback_counts_once_and_only_for_the_browser_that_started_it(
    client: FlaskClient, provider: FakeProvider, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A forged or replayed callback (login CSRF) signs no one in: its `state` is the session's own, used once."""
    signed_in = _sign_in(client, provider)
    replayed = client.get(signed_in.request.full_path)

    assert replayed.status_code == HTTPStatus.BAD_REQUEST
    with _serving(tmp_path / "another", monkeypatch, provider) as another_browser:
        assert another_browser.get(signed_in.request.full_path).status_code == HTTPStatus.BAD_REQUEST


def test_a_sign_in_the_provider_refused_says_why(client: FlaskClient) -> None:
    client.get("/login")

    refused = client.get("/oidc/callback?error=access_denied&error_description=Not+assigned+to+this+app")

    assert refused.status_code == HTTPStatus.FORBIDDEN
    assert "Not assigned to this app" in refused.text


def test_signing_out_signs_out_of_the_provider_too_naming_the_sign_in(
    client: FlaskClient, provider: FakeProvider
) -> None:
    """Else the provider, still signed in, would sign the browser straight back in on its next visit."""
    _sign_in(client, provider)

    signed_out = client.get("/sign-out")

    assert signed_out.location.startswith(f"{provider.url}/sign-out?tenant=1&")
    assert _asked(signed_out.location) == {
        "tenant": "1",
        "client_id": CLIENT_ID,
        "post_logout_redirect_uri": "http://localhost/",
        "id_token_hint": provider.issued[-1],
    }
    assert _whoami(client).status_code == HTTPStatus.UNAUTHORIZED


@pytest.mark.parametrize(
    ("ends_sessions", "sign_out_at_provider"),
    [
        pytest.param(False, "true", id="a-provider-that-signs-no-one-out"),
        pytest.param(True, "false", id="turned-off"),
    ],
)
def test_signing_out_of_dlboard_alone_returns_to_the_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: FakeProvider,
    ends_sessions: bool,
    sign_out_at_provider: str,
) -> None:
    provider.ends_sessions = ends_sessions
    monkeypatch.setenv("DLBOARD_OIDC_SIGN_OUT_AT_PROVIDER", sign_out_at_provider)
    with _serving(tmp_path, monkeypatch, provider) as client:
        _sign_in(client, provider)

        signed_out = client.get("/sign-out")

        assert signed_out.location == "/"
        assert _whoami(client).status_code == HTTPStatus.UNAUTHORIZED


def test_keys_the_provider_rotates_to_are_fetched_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: FakeProvider
) -> None:
    monkeypatch.setenv("DLBOARD_OIDC_KEY_REFRESH_SECONDS", "0")
    with _serving(tmp_path, monkeypatch, provider) as client:
        _sign_in(client, provider)
        client.get("/sign-out")
        provider.rotate_keys()

        _sign_in(client, provider)

        assert _whoami(client).get_json()["username"] == "alice"


class ClaimsCase(NamedTuple):
    """A deployment's claim settings, what the ID token says, and the account it should make."""

    settings: dict[str, str]
    claims: dict[str, object]
    username: str
    groups: list[str]


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            ClaimsCase({}, {"preferred_username": None, "groups": "ml"}, "alice@example.com", ["ml"]),
            id="email-without-a-username-and-one-group-as-a-string",
        ),
        pytest.param(
            ClaimsCase(
                {"DLBOARD_OIDC_USERNAME_CLAIM": "upn", "DLBOARD_OIDC_GROUPS_CLAIM": "roles"},
                {"upn": "alice.upn@example.com", "roles": ["ml-admins"]},
                "alice.upn@example.com",
                ["ml-admins"],
            ),
            id="entra-upn-and-app-roles",
        ),
    ],
)
def test_an_account_is_named_and_grouped_by_the_claims_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: FakeProvider, case: ClaimsCase
) -> None:
    for name, value in case.settings.items():
        monkeypatch.setenv(name, value)
    provider.claims = case.claims
    with _serving(tmp_path, monkeypatch, provider) as client:
        _sign_in(client, provider)

        user = get_system_data_store(client.application.extensions[DASH_APP_EXTENSION]).find_user(
            case.username
        )
        assert user is not None
        assert (user.groups, user.scopes) == (case.groups, [])


def test_a_provider_that_calls_itself_another_issuer_is_refused_saying_what_to_set(
    client: FlaskClient, provider: FakeProvider
) -> None:
    """Its tokens would name that issuer, so none of them would check out against the one configured."""
    provider.calls_itself = "https://another-issuer.example"

    refused = client.get("/login")

    assert refused.status_code == HTTPStatus.BAD_GATEWAY
    assert "DLBOARD_OIDC_ISSUER" in refused.text


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        pytest.param("DLBOARD_OIDC_ISSUER", None, id="no-issuer"),
        pytest.param("DLBOARD_OIDC_CLIENT_ID", None, id="no-client"),
        pytest.param("DLBOARD_OIDC_ISSUER", "example.okta.com", id="an-issuer-that-is-not-a-url"),
        pytest.param("DLBOARD_OIDC_USERNAME_CLAIM", "nickname", id="a-claim-it-does-not-read"),
    ],
)
def test_a_deployment_misconfigured_does_not_start_naming_the_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: FakeProvider, setting: str, value: str | None
) -> None:
    _settings(tmp_path, monkeypatch, provider)
    if value is None:
        monkeypatch.delenv(setting)
    else:
        monkeypatch.setenv(setting, value)
    with pytest.raises(ValidationError, match=f"(?i){setting.removeprefix('DLBOARD_OIDC_')}"):
        build_app([sqlite, filesystem, *OIDC_AUTH, *BUILTIN_BACKEND])


def _store(client: FlaskClient) -> SQLStoreBase[Any]:
    store = get_system_data_store(client.application.extensions[DASH_APP_EXTENSION])
    assert isinstance(store, SQLStoreBase)
    return store


def _recheck(client: FlaskClient) -> None:
    run_task(client.application.extensions[DASH_APP_EXTENSION], _OidcTask.RECHECK)


def test_someone_the_provider_removed_is_disabled_and_their_token_stops_until_it_lets_them_in_again(
    client: FlaskClient, provider: FakeProvider, clock: Clock
) -> None:
    """#822: a token never passes the provider, so the server renews their sign-in itself, and learns of it then."""
    _sign_in(client, provider)
    store = _store(client)
    alice = store.find_user("alice")
    assert alice is not None
    _, token = mint_api_token(store, alice, "training")
    bearer = {"Authorization": f"Bearer {token}"}
    provider.removed = True
    clock.advance(hours=25)

    _recheck(client)

    assert client.get(f"/{WHOAMI_PATH}", headers=bearer).status_code == HTTPStatus.UNAUTHORIZED
    assert _whoami(client).status_code == HTTPStatus.UNAUTHORIZED  # and their browser's session
    provider.removed = False
    _sign_in(client, provider)
    assert client.get(f"/{WHOAMI_PATH}", headers=bearer).get_json()["username"] == "alice"


def test_a_renewed_sign_in_brings_their_groups_and_admin_up_to_date(
    client: FlaskClient, provider: FakeProvider, clock: Clock
) -> None:
    """Admin by `DLBOARD_ADMIN_GROUPS` goes with the group, though they never signed in again. The token is kept sealed."""
    _sign_in(client, provider)
    provider.claims = {"groups": ["ml"]}
    clock.advance(hours=25)

    _recheck(client)

    store = _store(client)
    alice = store.find_user("alice")
    assert alice is not None
    assert (alice.groups, models.Scope.ALL in alice.scopes, alice.disabled_at) == (["ml"], False, None)
    (kept,) = store.refresh_credentials_due(pendulum.now("UTC").add(hours=1), limit=10)
    assert kept.checked_at == pendulum.now("UTC")
    assert not any(issued in kept.encrypted_token.get_secret_value() for issued in provider.refresh_tokens)


def test_a_provider_that_gives_no_refresh_tokens_is_never_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: FakeProvider, clock: Clock
) -> None:
    """Google offers no `offline_access`: nothing is asked for it, and nothing it would refuse changes anything."""
    provider.renews = False
    with _serving(tmp_path, monkeypatch, provider) as client:
        _sign_in(client, provider)
        provider.removed = True
        clock.advance(hours=25)

        _recheck(client)

        assert _whoami(client).get_json()["username"] == "alice"


def test_a_changed_secret_key_with_the_old_one_as_a_fallback_signs_no_one_out_and_loses_no_refresh_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: FakeProvider, clock: Clock
) -> None:
    """The old key still believes its sessions and opens its refresh tokens; the next renewal seals them with the new."""
    old_key = deployment_settings(provider)["DLBOARD_SECRET_KEY"]
    with _serving(tmp_path, monkeypatch, provider) as client:
        _sign_in(client, provider)
        cookie = client.get_cookie("session")
    assert cookie is not None

    def rotated(*fallbacks: str) -> Dash:
        _settings(tmp_path, monkeypatch, provider)
        monkeypatch.setenv("DLBOARD_SECRET_KEY", "a-new-secret-at-least-32-characters-long")
        monkeypatch.setenv("DLBOARD_SECRET_KEY_FALLBACKS", ",".join(fallbacks))
        return build_app([sqlite, filesystem, *OIDC_AUTH, *BUILTIN_BACKEND])

    with_fallback = rotated(old_key)
    try:
        browser: FlaskClient = with_fallback.server.test_client()
        browser.set_cookie("session", cookie.value)
        assert _whoami(browser).get_json()["username"] == "alice"
        clock.advance(hours=25)
        run_task(with_fallback, _OidcTask.RECHECK)  # opened with the old key, sealed with the new
    finally:
        dispose_stores(with_fallback)

    new_alone = rotated()
    try:
        provider.claims = {"groups": ["ml"]}
        clock.advance(hours=25)
        run_task(new_alone, _OidcTask.RECHECK)
        alice = get_system_data_store(new_alone).find_user("alice")
        assert alice is not None
        assert (alice.groups, alice.disabled_at) == (["ml"], None)  # renewed: the new key alone opened it
    finally:
        dispose_stores(new_alone)


@pytest.mark.parametrize(
    ("claims", "expires_in_days", "granted"),
    [
        pytest.param({}, 30, models.ProjectRole.EDITOR, id="her-verified-email"),
        pytest.param({"email_verified": None}, 30, None, id="an-email-the-provider-did-not-verify"),
        pytest.param({}, -1, None, id="an-invite-that-expired"),
    ],
)
def test_an_invite_to_an_email_becomes_a_grant_when_someone_signs_in_with_it_verified(
    client: FlaskClient,
    provider: FakeProvider,
    claims: dict[str, object],
    expires_in_days: int,
    granted: models.ProjectRole | None,
) -> None:
    """#821: a project is shared before she ever signed in, with the address her identity provider vouches for."""
    store = _store(client)
    project = store.create_project(models.NewProject(name="shared-early", description=""))
    store.set_project_invite(
        models.NewProjectInvite(
            project_id=project.id,
            email="Alice@Example.com",
            role=models.ProjectRole.EDITOR,
            expires_at=pendulum.now("UTC").add(days=expires_in_days),
        )
    )
    provider.claims = claims

    _sign_in(client, provider)

    alice = store.find_user("alice")
    assert alice is not None
    held = store.list_project_grants([project.id], user_ids=[alice.id])
    assert [g.role for g in held] == ([granted] if granted is not None else [])
    # A verified sign-in uses up every invite to the address, expired or not; an unverified one leaves it waiting.
    assert len(store.list_project_invites([project.id])) == (0 if claims == {} else 1)


def test_an_invite_never_changes_a_grant_its_invitee_already_holds(
    client: FlaskClient, provider: FakeProvider
) -> None:
    _sign_in(client, provider)
    client.get("/sign-out")
    store = _store(client)
    alice = store.find_user("alice")
    assert alice is not None
    project = store.create_project(models.NewProject(name="already-hers", description=""))
    store.set_project_grant(
        models.NewProjectGrant(project_id=project.id, user_id=alice.id, role=models.ProjectRole.OWNER)
    )
    store.set_project_invite(
        models.NewProjectInvite(
            project_id=project.id,
            email="alice@example.com",
            role=models.ProjectRole.VIEWER,
            expires_at=pendulum.now("UTC").add(days=1),
        )
    )

    _sign_in(client, provider)

    assert [g.role for g in store.list_project_grants([project.id], user_ids=[alice.id])] == [
        models.ProjectRole.OWNER
    ]
    assert store.list_project_invites([project.id]) == []
