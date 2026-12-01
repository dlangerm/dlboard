"""
End-to-end: a deployment that signs people in with an OpenID Connect provider itself (`dlboard.plugins.OIDC_AUTH`, #882).

A fake provider serves its configuration, keys and token endpoint over real HTTP, so the whole flow runs: a signed-out
browser is sent to it, comes back with a code, and the ID token that code is redeemed for is checked before anyone is
signed in.
"""

from __future__ import annotations

import base64
import hashlib
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum, auto
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import parse_qs, unquote, urlsplit

import jwt
import pendulum
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from flask import Flask, jsonify, request
from pydantic import ValidationError
from werkzeug.serving import make_server

from dlboard import models
from dlboard._wire import WHOAMI_PATH
from dlboard.conftest import dispose_stores, run_task
from dlboard.plugins import BUILTIN_BACKEND, OIDC_AUTH
from dlboard.plugins.auth.oidc import _OidcTask
from dlboard.plugins.data_stores import filesystem, sqlite
from dlboard.serve import SQLStoreBase, get_system_data_store, mint_api_token
from dlboard.serve import app as build_app
from dlboard.serve._backend._app_slot import DASH_APP_EXTENSION

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator
    from pathlib import Path

    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
    from dash import Dash
    from flask import Response
    from flask.testing import FlaskClient
    from werkzeug.test import TestResponse

    from dlboard.conftest import Clock

_CLIENT_ID, _CLIENT_SECRET = "dlboard-client", "client-secret-of-at-least-32-bytes!"
_HTML = {"Accept": "text/html"}


class Signer(StrEnum):
    """Who signs the next ID token the fake provider issues."""

    PROVIDER = auto()
    STRANGER = auto()
    CLIENT_SECRET = auto()
    NOBODY = auto()


def _new_key() -> RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@dataclass
class FakeProvider:
    """An OIDC provider that has signed alice in: it issues a code for each sign-in the test approves."""

    url: str = ""
    key: RSAPrivateKey = field(default_factory=_new_key)
    kid: str = "key-1"
    calls_itself: str | None = None
    ends_sessions: bool = True
    """Whether it signs browsers out, at an `end_session_endpoint`."""
    issued: list[str] = field(default_factory=list[str])
    claims: dict[str, object] = field(default_factory=dict[str, object])
    """What the next ID token says beyond, or instead of, alice's own claims; a `None` leaves that claim out."""
    signer: Signer = Signer.PROVIDER
    approved: dict[str, tuple[str, str]] = field(default_factory=dict[str, tuple[str, str]])
    """Each code issued, with the `nonce` and PKCE challenge of the sign-in it is for."""
    renews: bool = True
    """Whether it offers `offline_access`, and so gives refresh tokens."""
    refresh_tokens: list[str] = field(default_factory=list[str])
    removed: bool = False
    """Whether alice has been removed from it: it renews none of her sign-ins."""

    def rotate_keys(self) -> None:
        self.key, self.kid = _new_key(), f"{self.kid}-next"

    def id_token(self, nonce: str | None) -> str:
        """An ID token for alice, for the sign-in with `nonce`, or (`None`) for a renewed one, which answers no sign-in."""
        # Wall-clock seconds, not monotonic: `iat` and `exp` are Unix times, which PyJWT checks against `time.time()`
        # (a monotonic clock starts anywhere). Not `pendulum.now` either, which a test may have moved on.
        now = int(time.time())
        alice: dict[str, object] = {
            "iss": self.url,
            "aud": _CLIENT_ID,
            "sub": "00u-alice",
            "preferred_username": "alice",
            "email": "alice@example.com",
            "groups": ["ml", "ops"],
            "nonce": nonce,
            "iat": now,
            "exp": now + 300,
        }
        claims = {name: value for name, value in {**alice, **self.claims}.items() if value is not None}
        match self.signer:
            case Signer.PROVIDER:
                return jwt.encode(claims, self.key, "RS256", headers={"kid": self.kid})
            case Signer.STRANGER:
                return jwt.encode(claims, _new_key(), "RS256", headers={"kid": self.kid})
            case Signer.CLIENT_SECRET:
                return jwt.encode(claims, _CLIENT_SECRET, "HS256")
            case Signer.NOBODY:
                return jwt.encode(claims, "", "none")

    def configuration(self) -> Response:
        return jsonify(
            issuer=self.calls_itself or self.url,
            authorization_endpoint=f"{self.url}/authorize",
            token_endpoint=f"{self.url}/token",
            jwks_uri=f"{self.url}/keys",
            id_token_signing_alg_values_supported=["RS256", "HS256", "none"],
            scopes_supported=["openid", "profile", "email", *(["offline_access"] if self.renews else [])],
            **({"end_session_endpoint": f"{self.url}/sign-out?tenant=1"} if self.ends_sessions else {}),
        )

    def keys(self) -> Response:
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        return jsonify(keys=[{**jwk, "kid": self.kid}])

    def _refresh_token(self) -> str | None:
        """A new refresh token, which only it renews, if this provider gives them."""
        if not self.renews:
            return None
        self.refresh_tokens.append(f"refresh-{len(self.refresh_tokens)}")
        return self.refresh_tokens[-1]

    def token(self) -> Response | tuple[Response, int]:
        auth = request.authorization
        # RFC 6749 2.3.1: each half of the Basic credentials is form-encoded.
        sent = (unquote(auth.username or ""), unquote(auth.password or "")) if auth else None
        refused = jsonify(error="invalid_grant", error_description="refused"), HTTPStatus.BAD_REQUEST
        if sent != (_CLIENT_ID, _CLIENT_SECRET):
            return jsonify(error="invalid_client"), HTTPStatus.UNAUTHORIZED
        if request.form["grant_type"] == "refresh_token":
            # Only the newest is renewed (they rotate), and none once alice has been removed.
            if self.removed or request.form["refresh_token"] != self.refresh_tokens[-1]:
                return refused
            return jsonify(
                id_token=self.id_token(None), refresh_token=self._refresh_token(), token_type="Bearer"
            )
        nonce, challenge = self.approved.pop(request.form["code"], ("", ""))
        verifier = request.form["code_verifier"].encode()
        proven = base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).rstrip(b"=").decode()
        if proven != challenge:
            return refused
        self.issued.append(self.id_token(nonce))
        return jsonify(
            id_token=self.issued[-1],
            refresh_token=self._refresh_token(),
            token_type="Bearer",
            access_token="unused",
        )

    def app(self) -> Flask:
        idp = Flask("fake-oidc-provider")
        idp.add_url_rule("/.well-known/openid-configuration", view_func=self.configuration)
        idp.add_url_rule("/keys", view_func=self.keys)
        idp.add_url_rule("/token", view_func=self.token, methods=["POST"])
        return idp


@pytest.fixture
def provider() -> Iterator[FakeProvider]:
    fake = FakeProvider()
    server = make_server("127.0.0.1", 0, fake.app(), threaded=True)
    fake.url = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield fake
    finally:
        server.shutdown()
        thread.join()


def _settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: FakeProvider) -> None:
    for name, value in {
        "DLBOARD_SQLITE_LOCATION": str(tmp_path / "db.sqlite"),
        "DLBOARD_ARTIFACT_STORE_LOCATION": str(tmp_path / "artifacts"),
        "DLBOARD_SECRET_KEY": "test-secret-at-least-32-characters-long",
        "DLBOARD_SECURE_COOKIES": "false",  # the test client speaks plain HTTP
        "DLBOARD_OIDC_ISSUER": provider.url,
        "DLBOARD_OIDC_CLIENT_ID": _CLIENT_ID,
        "DLBOARD_OIDC_CLIENT_SECRET": _CLIENT_SECRET,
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
        _CLIENT_ID,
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
            {"aud": [_CLIENT_ID, "another-client"]}, Signer.PROVIDER, id="shared-with-another-client"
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
        "client_id": _CLIENT_ID,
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
    old_key = "test-secret-at-least-32-characters-long"  # what `_settings` signs with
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
