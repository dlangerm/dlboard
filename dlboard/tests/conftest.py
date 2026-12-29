"""
Fixtures shared by the tests here: one composed app for the browser-driven ones, served on a real socket, and a fake
OpenID Connect provider for the ones that sign people in with one (`OIDC_AUTH`).

The fake is served over real HTTP too. It publishes its configuration and keys, approves every sign-in it is sent at
`/authorize` (a browser following the whole flow), and redeems codes and renews sign-ins as a test tells it to.
"""

from __future__ import annotations

import atexit
import base64
import hashlib
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum, auto
from http import HTTPStatus
from typing import TYPE_CHECKING, override
from urllib.parse import unquote, urlencode

import jwt
import pytest
import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from flask import Flask, jsonify, redirect, request
from werkzeug.serving import make_server

from dlboard import models
from dlboard._identity import resolve_username
from dlboard.client._rest_api import BasicDlboardAPI
from dlboard.conftest import closing_responses
from dlboard.plugins import LOCAL_DEPLOYMENT_DEFAULT
from dlboard.serve import app as build_app
from dlboard.serve import get_system_data_store

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator

    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
    from dash import Dash
    from flask import Response
    from playwright.sync_api import Locator, Page
    from werkzeug.wrappers import Response as BaseResponse

    from dlboard.client.run import Run


@pytest.fixture(scope="session")
def dlboard_app(tmp_path_factory: pytest.TempPathFactory) -> Dash:
    """
    A fully wired dlboard app (the `dlboard serve local` plugin bundle) backed by a throwaway sqlite db.

    Session-scoped, matching how the real app runs: exactly one process builds it once. Chart
    plugins register their `ChartType` into a process-global registry on `plug()` and reject a
    second registration of the same name, so building the app more than once per process (e.g. a
    fresh one per test) isn't safe here the way it is for the isolated unit tests.
    """
    tmp_path = tmp_path_factory.mktemp("dlboard-browser")
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("DLBOARD_SQLITE_LOCATION", str(tmp_path / "test.sqlite"))
    monkeypatch.setenv("DLBOARD_ARTIFACT_STORE_LOCATION", str(tmp_path / "artifacts"))
    try:
        app = build_app(LOCAL_DEPLOYMENT_DEFAULT)
    finally:
        monkeypatch.undo()

    # Dash's callback-graph checks (circular dependencies, two callbacks writing to the same/an
    # overlapping output without `allow_duplicate=True`, a pattern-matching Output/Input mismatch,
    # ...) run client-side in dash-renderer, only when the server tells it to -- serving via a
    # plain `werkzeug` server the way `live_server_url` does (rather than `app.run(debug=...)`)
    # skips that entirely by default, same as a production deployment does. Turning it on here
    # means this suite -- the one place callbacks actually run end to end -- catches that whole
    # class of wiring mistake, not just a developer happening to notice it running `dlboard serve
    # local` in debug mode. `dev_tools_hot_reload`/`dev_tools_ui` are off -- neither is needed to
    # trigger the validation itself, and hot-reload's periodic polling and the dev-tools UI's own
    # DOM footprint are both pure noise (or, for the layout-geometry tests, actively
    # counterproductive) in a test session.
    app.enable_dev_tools(dev_tools_hot_reload=False, dev_tools_ui=False)
    # The first user an app sees is its admin (the bootstrap grant), and the browser tests drive the app as the OS user: if a
    # test that seeds data as someone else came first in a session -- a subset of the suite, in an order the full one never
    # runs in -- it would be the admin, and the viewer unable to delete a run of a project they made.
    with app.server.app_context():
        get_system_data_store(app).get_or_create_user(models.Principal.unverified(resolve_username()))
    return app


@pytest.fixture(scope="session")
def live_server_url(dlboard_app: Dash) -> Iterator[str]:
    """Serve `dlboard_app` on a background thread for the duration of the test session."""
    server = make_server("127.0.0.1", 0, closing_responses(dlboard_app.server))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()


@pytest.fixture(autouse=True)
def _session_app_is_current(request: pytest.FixtureRequest) -> Iterator[None]:
    """
    In a browser test of `dlboard_app`, read stores off it, not whichever app the process built last.

    Off the request thread there is no request to say which app is meant, and other test modules build
    apps of their own; with its Flask app context pushed, `get_system_data_store()` resolves this one.
    """
    if request.node.get_closest_marker("browser") is None or "dlboard_app" not in request.fixturenames:
        yield
        return
    app: Dash = request.getfixturevalue("dlboard_app")
    with app.server.app_context():
        yield


@pytest.fixture(autouse=True)
def fork_modal(request: pytest.FixtureRequest) -> Locator | None:
    """
    In a test in a browser, keep the view an edit branches into, as soon as the modal asking whether to covers the page.

    The first edit to a page that isn't yours (the shared page, in most tests) branches into a view of your own and asks
    whether to keep it, and nothing else can be clicked until it is answered. A test that asserts the modal removes this
    handler (`page.remove_locator_handler(fork_modal)`) to answer it itself. By marker, not by a fixture named `page`:
    a test of the docs has a `page` of its own, a file's name.
    """
    if not any(request.node.get_closest_marker(marker) for marker in ("browser", "screenshots")):
        return None
    page: Page = request.getfixturevalue("page")
    modal = page.get_by_role("dialog", name="Saved to a new view of your own")
    page.add_locator_handler(modal, lambda found: found.get_by_role("button", name="Keep my view").click())
    return modal


@pytest.fixture
def console_errors(page: Page) -> list[str]:
    """Collect any browser console errors raised while the test runs (e.g. a failed callback)."""
    errors: list[str] = []
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    return errors


CLIENT_ID, CLIENT_SECRET = "dlboard-client", "client-secret-of-at-least-32-bytes!"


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
            "aud": CLIENT_ID,
            "sub": "00u-alice",
            "preferred_username": "alice",
            "email": "alice@example.com",
            "email_verified": True,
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
                return jwt.encode(claims, CLIENT_SECRET, "HS256")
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
        if sent != (CLIENT_ID, CLIENT_SECRET):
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

    def authorize(self) -> BaseResponse:
        """Approve the sign-in a browser was sent here for, at once, as alice (or whom `claims` names)."""
        code = f"code-{len(self.approved)}"
        self.approved[code] = (request.args["nonce"], request.args["code_challenge"])
        return redirect(
            f"{request.args['redirect_uri']}?{urlencode({'code': code, 'state': request.args['state']})}"
        )

    def app(self) -> Flask:
        idp = Flask("fake-oidc-provider")
        idp.add_url_rule("/.well-known/openid-configuration", view_func=self.configuration)
        idp.add_url_rule("/keys", view_func=self.keys)
        idp.add_url_rule("/authorize", view_func=self.authorize)
        idp.add_url_rule("/token", view_func=self.token, methods=["POST"])
        return idp


@contextmanager
def serving() -> Generator[FakeProvider]:
    """A fake provider, served on a free port of this machine, for as long as the block lasts."""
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


def deployment_settings(provider: FakeProvider) -> dict[str, str]:
    """The `DLBOARD_*` settings of a deployment that signs people in with `provider`, over plain HTTP."""
    return {
        "DLBOARD_SECRET_KEY": "test-secret-at-least-32-characters-long",
        "DLBOARD_SECURE_COOKIES": "false",
        "DLBOARD_OIDC_ISSUER": provider.url,
        "DLBOARD_OIDC_CLIENT_ID": CLIENT_ID,
        "DLBOARD_OIDC_CLIENT_SECRET": CLIENT_SECRET,
    }


def stop_shipping(started: Run) -> None:
    """Stop a finished test run's shippers and exit hook, so nothing is left for interpreter exit."""
    atexit.unregister(started._exit_hook)
    shipping = started._shipping
    assert shipping is not None
    for shipper in (shipping.metrics, shipping.artifacts):
        shipper.worker.stop()


class DownAfter(BasicDlboardAPI):
    """A server that goes down after taking `calls` metric batches: what fills it is stopped partway, as a killed one is."""

    def __init__(self, url: str, calls: int) -> None:
        super().__init__(url)
        self.calls = calls

    @override
    def log_metric_batch(self, metrics: list[models.LoggedMetrics]) -> None:
        if self.calls == 0:
            msg = "the server went down"
            raise requests.ConnectionError(msg)
        self.calls -= 1
        super().log_metric_batch(metrics)
