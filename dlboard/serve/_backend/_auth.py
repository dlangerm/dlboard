"""
Authentication: resolving every request to a `User` before anything else sees it.

One `before_request` gate (`install_request_gate`) covers every route on the app -- pages, Dash
callbacks (ordinary Flask POSTs), REST, artifact downloads -- so no route can forget to check. It
tries, in order: an API token (`Authorization: Bearer dlb_...`), a signed-in session, then the
`AuthProvider` itself. Whoever that resolves to is bound to the request, and `get_current_user()`
reads it back; a request it can't resolve never reaches its route at all.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from http import HTTPMethod, HTTPStatus
from typing import TYPE_CHECKING, Any, Final, override
from urllib.parse import urlsplit, urlunsplit

import pendulum
from flask import g, has_request_context, jsonify, redirect, request, session
from flask.sessions import SecureCookieSessionInterface
from itsdangerous import BadSignature
from pydantic import NonNegativeInt, PositiveInt, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from structlog.stdlib import get_logger

from dlboard import models
from dlboard._comma_separated import CommaSeparated
from dlboard.serve._backend import _api_tokens
from dlboard.serve._backend._app_slot import AppSlot
from dlboard.serve._url import relative_path

if TYPE_CHECKING:
    from collections.abc import Callable

    from dash import Dash
    from flask import Flask, Request
    from flask.sessions import SecureCookieSession
    from werkzeug.wrappers import Response as BaseResponse

    from dlboard.models import AuthProvider, DataStore, User

_log = get_logger(__name__)

AUTH_PROVIDER: AppSlot[AuthProvider[...]] = AppSlot("auth provider")
PUBLIC_ENDPOINTS: AppSlot[set[str]] = AppSlot("public endpoints")
RUN_TOKEN_ENDPOINTS: AppSlot[set[str]] = AppSlot("run token endpoints")
AUTH_SETTINGS: AppSlot[AuthSettings] = AppSlot("auth settings")

set_auth_provider = AUTH_PROVIDER.set
get_auth_provider = AUTH_PROVIDER.get
get_auth_settings = AUTH_SETTINGS.get


class UnauthenticatedRequestError(RuntimeError):
    """`get_current_user()` ran outside a request, or on one that never went through the request gate."""


class _Mime(StrEnum):
    JSON = "application/json"
    HTML = "text/html"


SIGN_OUT_PATH: Final = "/sign-out"
"""Ends the browser's session, then returns it to the app (and so, signed out, to the provider's login)."""

_SESSION_USER_ID: Final = "uid"
_SESSION_EPOCH: Final = "epoch"

_SAFE_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS"})
"""Methods that must never have a side effect -- never worth blocking cross-site, and blocking them
would break an ordinary cross-site `<img>`/link to something like `/artifact/<id>`."""

_MIN_SECRET_KEY_LENGTH: Final = 32
"""Matches `openssl rand -hex 32`'s output length -- every "generate one" instruction in this
codebase (docker-compose.yml, docs/docker.md) already says this exact command."""

_PLACEHOLDER_SECRET_KEYS: Final = frozenset({"local-trial-only-change-me"})
"""Known placeholders this codebase itself ships (docker-compose.yml's trial stack) -- a deployment
that copied that file without following its own comment telling them to replace this."""


class AuthSettings(BaseSettings):
    """
    Deployment-wide auth settings, from `DLBOARD_*` env vars.

    Everything here only matters under an identity-verifying provider (see
    `AuthProvider.verifies_identity`) -- `dlboard serve local` needs none of it.
    """

    model_config = SettingsConfigDict(env_prefix="DLBOARD_")

    secret_key: SecretStr | None = None
    """Signs session cookies. Required under a verifying provider, and must match across every worker process."""

    secret_key_fallbacks: CommaSeparated[list[SecretStr]] = []
    """
    Keys `DLBOARD_SECRET_KEY` replaced, comma-separated: what they signed or sealed is still believed, and done again
    with the new key as it is next used (a session, an OIDC refresh token at its next renewal). Without them, changing the
    key signs everyone out and drops the refresh tokens. Remove them once a session lifetime and a recheck have passed.
    """

    session_lifetime_hours: PositiveInt = 24 * 14
    """How long a browser stays signed in."""

    session_clock_skew_seconds: NonNegativeInt = 120
    """
    How far ahead of this process's clock a session cookie's signature may be dated and still be accepted.

    Replicas (and one host across a clock step) never agree to the second, and every response
    re-signs the cookie, so without this a request landing on a node slightly behind the last
    signer is treated as signed out. See `SkewTolerantSessions`.
    """

    secure_cookies: bool = True
    """Only send the session cookie over HTTPS. Turn off only for plain-HTTP local testing."""

    admin_users: CommaSeparated[list[str]] = []
    """Comma-separated usernames granted `Scope.ALL` whenever they sign in -- how the first admin is made."""

    admin_groups: CommaSeparated[list[str]] = []
    """
    Comma-separated IdP groups whose members are granted `Scope.ALL` whenever they sign in, and lose it at a sign-in
    without the group (unless they were made admin some other way).
    """

    token_idle_days: PositiveInt | None = None
    """
    Turn an API token off once nothing has used it for this many days: a key left behind doesn't work for ever. Each
    use starts it over, so a job using its token never sees it stop (`_api_tokens.live`). Unset, they never idle out.
    """

    @property
    def token_idle(self) -> pendulum.Duration | None:
        """`token_idle_days`, as a duration."""
        return None if self.token_idle_days is None else pendulum.duration(days=self.token_idle_days)

    invite_days: PositiveInt = 30
    """
    How long an invite to a project by email waits for its invitee to sign in (#821): an address can pass to someone
    else, who must not take up an invite made for another.
    """

    @property
    def invite_for(self) -> pendulum.Duration:
        """`invite_days`, as a duration."""
        return pendulum.duration(days=self.invite_days)

    new_project_access: models.ProjectRole | None = None
    """The `Project.everyone_role` a newly created project starts with. Unset keeps new projects private."""


class RequestLimits(BaseSettings):
    """Request-size limits that apply regardless of auth provider -- `dlboard serve local` included."""

    model_config = SettingsConfigDict(env_prefix="DLBOARD_")

    max_upload_mb: PositiveInt = 256
    """
    Hard cap on any single request body, mainly artifact uploads.

    Flask rejects anything over this with a 413 as the body streams in, not after it's already
    filled memory or disk -- otherwise any editor (or, under anonymous auth, anyone at all) could
    fill either with one oversized upload.
    """

    @property
    def max_upload_bytes(self) -> int:
        """`max_upload_mb`, in bytes: the most any request body may be, decompressed or not."""
        return self.max_upload_mb * 1024 * 1024


def add_public_route(app: Dash, rule: str, view_func: Callable[..., Any], methods: list[str]) -> None:
    """
    Register a route a signed-out browser must be able to reach (a login form, an OIDC callback).

    Every other route on the app is behind the request gate. `rule` is prefix-relative, like
    every other plugin route (see `basic_rest_backend.plug`).
    """
    prefix = str(app.config.routes_pathname_prefix)  # pyrefly: ignore [unknown-argument-type]
    endpoint = prefix + rule
    app.server.add_url_rule(endpoint, endpoint=endpoint, view_func=view_func, methods=methods)
    PUBLIC_ENDPOINTS.setdefault(app, set).add(endpoint)


def allow_run_tokens(app: Dash, endpoint: str) -> None:
    """
    Let a run token reach `endpoint`: one of a run client's own calls (logging, finishing, a heartbeat).

    A run token reaches nothing else: every other route, pages and callbacks included, refuses it before it runs. What
    each of these routes does for it is then held to its run by `AuthorizingDataStore`.
    """
    RUN_TOKEN_ENDPOINTS.setdefault(app, set).add(endpoint)


def safe_next_path(next_path: str | None) -> str:
    """
    `next_path` reduced to a same-site path and query, else `/` -- so a login form's `?next=` can't redirect off-site.

    Rebuilt from the parsed path and query alone, so nothing it carried (scheme, host, fragment) survives.
    Browsers read a backslash as a slash, so a path that opens with `/` and a backslash is a protocol-relative URL in disguise.
    """
    target = urlsplit(next_path or "")
    if target.scheme or target.netloc or "\\" in target.path or not target.path.startswith("/"):
        return relative_path("/")
    return urlunsplit(("", "", target.path, target.query, ""))


def bind_current_user(user: User, run_id: models.RunId | None = None) -> None:
    """
    Make `user` who `get_current_user()` resolves to for the rest of the in-flight request, on `flask.g`.

    `run_id` is the one run the request may touch, when it came with a run token (see `find_run_scope`).
    """
    g.dlboard_user = user
    g.dlboard_run_scope = run_id


def find_run_scope() -> models.RunId | None:
    """The one run the in-flight request may touch, if it came with a run token; `None` for any other credential."""
    return g.dlboard_run_scope if has_request_context() and hasattr(g, "dlboard_run_scope") else None


def find_current_user() -> User | None:
    """The user the in-flight request was authenticated as, or `None` outside one (or on a public route)."""
    return g.dlboard_user if has_request_context() and hasattr(g, "dlboard_user") else None


def get_current_user() -> User:
    """The user the in-flight request was authenticated as (see `install_request_gate`)."""
    user = find_current_user()
    if user is None:
        msg = "No authenticated user for this request -- is it running behind the request gate?"
        raise UnauthenticatedRequestError(msg)
    return user


def _admin_now(user: User, principal: models.Principal, settings: AuthSettings) -> User:
    """
    `user`, made or unmade a configured admin by this sign-in: made one if `settings` names them, or a group of theirs.

    One made admin by a group alone is noted so, and loses it at a sign-in without the group: the identity provider
    owns who is in it. An admin made any other way is never taken away here; that is done deliberately, on the admin
    page.
    """
    by_name = user.username in settings.admin_users
    by_group = bool(principal.groups & set(settings.admin_groups))
    match (models.Scope.ALL in user.scopes, by_name or by_group, user.admin_from_group):
        case (False, True, _):
            _log.info("Granting configured admin scopes to user %s (%s)", user.id, user.username)
            return user.model_copy(
                update={"scopes": [*user.scopes, models.Scope.ALL], "admin_from_group": not by_name}
            )
        case (True, False, True):
            _log.info("Taking admin from user %s (%s): no longer in an admin group", user.id, user.username)
            kept = [scope for scope in user.scopes if scope is not models.Scope.ALL]
            return user.model_copy(update={"scopes": kept, "admin_from_group": False})
        case (True, True, True) if by_name:  # named an admin now: no group's to take away
            return user.model_copy(update={"admin_from_group": False})
        case _:
            return user


_SIGNED_IN_EVERY: Final = pendulum.duration(hours=1)
"""How often at most `User.signed_in_at` is written: far within any `DLBOARD_TOKEN_IDLE_DAYS`."""


def _seen_signed_in(user: User) -> User:
    """
    `user`, noted as signed in now (`User.signed_in_at`) if they weren't within `_SIGNED_IN_EVERY`, else as they are.

    A sign-in through the provider and a request on a session it started both count: someone using the app every day on
    a two-week session cookie is signed in, and their tokens must not idle out (`DLBOARD_TOKEN_IDLE_DAYS`). At most
    once an hour, as a provider that signs a browser in on every request (`trusted_header`) must not write on each.
    """
    now = pendulum.now(pendulum.UTC)
    if user.signed_in_at is not None and user.signed_in_at >= now - _SIGNED_IN_EVERY:
        return user
    return user.model_copy(update={"signed_in_at": now})


def sign_in(store: DataStore[...], principal: models.Principal, settings: AuthSettings) -> User | None:
    """
    The user `principal` is (created on first sign-in), or `None` if they've been disabled.

    Grants or takes away a configured admin (`_admin_now`), and notes that they signed in (`_seen_signed_in`).
    """
    user = store.get_or_create_user(principal)
    signed_in = _seen_signed_in(_admin_now(_let_back_in(user), principal, settings))
    if signed_in != user:
        signed_in = store.update_user(signed_in)
    if signed_in.disabled_at is not None:
        return None
    if principal.email is not None and principal.email_verified:
        _take_invites(store, signed_in, principal.email)
    return signed_in


def _take_invites(store: DataStore[...], user: User, email: str) -> None:
    """
    Turn the invites to `email` into `user`'s grants: their identity provider says they hold it (#821).

    A project they already hold a grant on keeps it, whatever the invite says: it is the owner's to change.
    """
    invites = store.take_project_invites(email, pendulum.now(pendulum.UTC))
    if not invites:
        return
    held = {
        g.project_id for g in store.list_project_grants([i.project_id for i in invites], user_ids=[user.id])
    }
    for invite in invites:
        if invite.project_id not in held:
            _log.info(
                "User %s (%s) takes up an invite to project %s", user.id, user.username, invite.project_id
            )
            store.set_project_grant(invite.grant_to(user.id))


def _let_back_in(user: User) -> User:
    """`user`, enabled again if it was their identity provider that disabled them: it has just let them sign in."""
    if not user.disabled_by_provider:
        return user
    _log.info("Enabling user %s (%s) again: their identity provider signed them in", user.id, user.username)
    return user.model_copy(update={"disabled_at": None, "disabled_by_provider": False})


def renew(store: DataStore[...], principal: models.Principal, settings: AuthSettings) -> User:
    """
    The user `principal` is, as their identity provider says they are now, without their having signed in (#822).

    The provider renewed their sign-in on its own (a refresh token): their email and groups are its, and a configured admin
    is made or unmade by them (`_admin_now`), but it is not a sign-in, so `User.signed_in_at` is left alone.
    """
    user = store.get_or_create_user(principal)
    renewed = _admin_now(user, principal, settings)
    return store.update_user(renewed) if renewed != user else user


def disable_by_provider(store: DataStore[...], user: User) -> None:
    """
    Disable `user` because their identity provider refused to renew their sign-in: their tokens and sessions stop.

    A user an admin disabled is left as they are, so that a later sign-in through the provider can't enable them.
    """
    if user.disabled_at is not None:
        return
    _log.info(
        "Disabling user %s (%s): their identity provider no longer lets them in", user.id, user.username
    )
    store.update_user(
        user.model_copy(update={"disabled_at": pendulum.now(pendulum.UTC), "disabled_by_provider": True})
    )


def start_session(user: User) -> None:
    """Sign the browser making this request in as `user`, for `AuthSettings.session_lifetime_hours`."""
    session.clear()
    session.permanent = True
    session[_SESSION_USER_ID] = user.id
    session[_SESSION_EPOCH] = user.session_epoch


def end_session() -> None:
    """Sign the browser making this request out."""
    session.clear()


def _session_user(store: DataStore[...]) -> User | None:
    user_id = session.get(_SESSION_USER_ID)
    if user_id is None:
        return None
    user = store.get_user(user_id)
    if user is None or user.disabled_at is not None or user.session_epoch != session.get(_SESSION_EPOCH):
        return None
    return user


def _bearer_dlboard_token() -> str | None:
    """The `Authorization: Bearer dlb_...` (or a run token's `dlr_...`) token on this request, or `None` if it's using anything else."""
    auth = request.authorization
    if (
        auth is not None
        and auth.type == "bearer"
        and (auth.token or "").startswith(_api_tokens.TOKEN_PREFIXES)
    ):
        return auth.token
    return None


def _authenticate(
    store: DataStore[...], provider: AuthProvider[...], settings: AuthSettings
) -> _api_tokens.Bearer | None:
    if (token := _bearer_dlboard_token()) is not None:
        # Anything claiming to be a dlboard token that doesn't check out (malformed or wrong) is a hard failure -- never quietly fall back to
        # some other identity for a caller that plainly meant to be this one.
        return _api_tokens.user_for_token(store, token, settings.token_idle)
    if provider.verifies_identity and (user := _session_user(store)) is not None:
        if (seen := _seen_signed_in(user)) != user:
            user = store.update_user(seen)
        return _api_tokens.Bearer(user, None)
    principal = provider.authenticate()
    user = sign_in(store, principal, settings) if principal is not None else None
    return _api_tokens.Bearer(user, None) if user is not None else None


def _same_site_request() -> bool:
    """
    Whether this request's own declared origin is this app's, not a cross-site page's.

    That distinction is what keeps a cross-site page from riding the browser's ambient session
    cookie. `Sec-Fetch-Site` (sent by every modern browser on every request) is authoritative when
    present:
    `same-origin` or `none` (not a fetch at all -- a typed URL, a bookmark) means the browser itself
    vouches for this. Falls back to `Origin`, sent on any cross-site request a browser this old
    would still make (including a plain cross-site form POST, which gets no `Sec-Fetch-Site` either)
    -- missing entirely only for a same-origin navigation old enough to lack both, never a cross-site
    POST/PUT/DELETE/PATCH.
    """
    fetch_site = request.headers.get("Sec-Fetch-Site")
    if fetch_site is not None:
        return fetch_site in ("same-origin", "none")
    origin = request.headers.get("Origin")
    return origin is None or urlsplit(origin).netloc == request.host


def _refusal(app: Dash, provider: AuthProvider[...], bearer: _api_tokens.Bearer) -> str | None:
    """
    Why this authenticated request is refused (a 403), or `None` if it isn't.

    A run token reaches only the routes `allow_run_tokens` opened to it. A bearer token is never ambient -- a cross-site
    page can't attach one a browser didn't already hand it, so only a session-cookie-authenticated request needs the
    cross-site check at all. Every password-auth form route (login, signup, account) already carries its own CSRF token
    (`password.py`'s `_require_csrf`) and is public pre-auth anyway; the check instead covers every *other*
    state-changing route -- the REST API and Dash's own callback endpoint -- which ride the cookie with no token of their
    own.
    """
    if bearer.run_id is not None and request.endpoint not in (RUN_TOKEN_ENDPOINTS.find(app) or set[str]()):
        return "A run token only logs to its own run"
    if (
        provider.verifies_identity
        and request.method not in _SAFE_METHODS
        and _bearer_dlboard_token() is None
        and not _same_site_request()
    ):
        return "Cross-site request blocked"
    return None


def _challenge(provider: AuthProvider[...]) -> BaseResponse | tuple[BaseResponse, int]:
    """Send a signed-out browser to sign in; tell anything else (a callback, a script) it's a 401."""
    login = provider.login_url(request.full_path.rstrip("?"))
    # A browser *prefers* HTML; a script's `Accept: */*` merely tolerates it, and must get a plain 401
    # rather than be redirected to a login form it would happily follow to a 200.
    prefers_html = request.accept_mimetypes.best_match([_Mime.JSON, _Mime.HTML]) == _Mime.HTML
    if login is not None and request.method == HTTPMethod.GET and prefers_html:
        return redirect(login)
    return jsonify(error="Authentication required"), HTTPStatus.UNAUTHORIZED


def _sign_out() -> BaseResponse:
    """End the browser's session, then send it where the provider signs it out too, if it does (`sign_out_url`)."""
    after = get_auth_provider().sign_out_url()
    end_session()
    return redirect(after or relative_path("/"))


class SkewTolerantSessions(SecureCookieSessionInterface):
    """
    Flask's cookie sessions, minus its rejection of a cookie signed slightly in the future.

    Flask refuses a cookie whose signature timestamp is later than the verifier's own clock and
    quietly treats it as no session at all: a 401 on the request, or -- on the login form, whose CSRF
    token lives in the session -- a 400 on the POST. Behind several replicas, or across one clock
    step, that happens to perfectly good cookies: every response re-signs the cookie, so a request
    that lands on a node a hair behind the one that last signed it fails. Only the lower bound is
    relaxed, by `leeway`; a cookie older than `PERMANENT_SESSION_LIFETIME` still expires exactly as
    before. Forgery is no easier either way (the timestamp is covered by the signature), and signing
    a user out is unaffected -- that's `_session_user`'s `session_epoch`/`disabled_at` check.
    """

    def __init__(self, leeway: timedelta) -> None:
        super().__init__()
        self._leeway = leeway

    @override
    def open_session(self, app: Flask, request: Request) -> SecureCookieSession | None:
        serializer = self.get_signing_serializer(app)
        cookie = request.cookies.get(self.get_cookie_name(app))
        if serializer is None or not cookie:
            return super().open_session(app, request)
        try:
            # No `max_age`: only the signature is checked here; the age is judged below.
            data, signed_at = serializer.loads(cookie, return_timestamp=True)
        except BadSignature:
            return self.session_class()
        age = pendulum.now("UTC") - signed_at  # pyrefly: ignore [unknown-variable-type]
        if not -self._leeway <= age <= app.permanent_session_lifetime:
            return self.session_class()
        return self.session_class(data)


def _username_taken(taken: models.UsernameTakenError) -> tuple[BaseResponse, int]:
    """A new identity under a name its identity provider gave someone else first: theirs to sort out, not a server error."""
    return jsonify(error=f"{taken}: ask an admin"), HTTPStatus.FORBIDDEN


def _checked_key(setting: str, key: SecretStr) -> str:
    """`key`, unless it is a placeholder or too short to sign with: then startup fails, naming `setting`."""
    secret = key.get_secret_value()
    if secret in _PLACEHOLDER_SECRET_KEYS:
        msg = (
            f"{setting} is still a placeholder from docker-compose.yml's local-trial "
            "stack -- generate a real one with `openssl rand -hex 32` before using this anywhere "
            "that outlives `docker compose down`."
        )
        raise ValueError(msg)
    if len(secret) < _MIN_SECRET_KEY_LENGTH:
        msg = (
            f"{setting} has a key of only {len(secret)} characters -- anyone who guesses or "
            f"brute-forces it can forge a session for any user. Generate at least "
            f"{_MIN_SECRET_KEY_LENGTH} with `openssl rand -hex 32`."
        )
        raise ValueError(msg)
    return secret


def install_request_gate(app: Dash, store_for: Callable[[], DataStore[...]]) -> None:
    """
    Put every route on `app` (except `add_public_route` ones) behind authentication.

    `store_for` returns the unwrapped data store -- resolving who a caller is necessarily happens
    before there's anyone to authorize against.
    """
    provider = get_auth_provider(app)
    settings = AuthSettings()
    AUTH_SETTINGS.set(app, settings)
    app.server.config["MAX_CONTENT_LENGTH"] = RequestLimits().max_upload_bytes
    app.server.register_error_handler(models.UsernameTakenError, _username_taken)
    if provider.verifies_identity:
        if settings.secret_key is None:
            msg = f"The {provider.display_name} auth provider needs DLBOARD_SECRET_KEY set to sign sessions"
            raise ValueError(msg)
        app.server.secret_key = _checked_key("DLBOARD_SECRET_KEY", settings.secret_key)
        # A session a fallback signed is still believed (Flask's own), and then signed again with the key.
        app.server.config["SECRET_KEY_FALLBACKS"] = [
            _checked_key("DLBOARD_SECRET_KEY_FALLBACKS", fallback)
            for fallback in settings.secret_key_fallbacks
        ]
        app.server.config.update(
            SESSION_COOKIE_HTTPONLY=True,
            SESSION_COOKIE_SECURE=settings.secure_cookies,
            SESSION_COOKIE_SAMESITE="Lax",
            PERMANENT_SESSION_LIFETIME=timedelta(hours=settings.session_lifetime_hours),
        )
        app.server.session_interface = SkewTolerantSessions(
            pendulum.duration(seconds=settings.session_clock_skew_seconds)
        )
        add_public_route(app, SIGN_OUT_PATH.lstrip("/"), _sign_out, ["GET"])

    def gate() -> BaseResponse | tuple[BaseResponse, int] | None:
        public = PUBLIC_ENDPOINTS.find(app) or set[str]()
        if request.endpoint in public:
            return None
        bearer = _authenticate(store_for(), provider, settings)
        if bearer is None:
            return _challenge(provider)
        if (refusal := _refusal(app, provider, bearer)) is not None:
            return jsonify(error=refusal), HTTPStatus.FORBIDDEN
        bind_current_user(bearer.user, bearer.run_id)
        return None

    # First, ahead of Dash's own `before_request` hook: that one renders the layout on the first
    # request, which (via the header's user menu) needs the user this gate resolves.
    app.server.before_request_funcs.setdefault(None, []).insert(0, gate)

    def add_security_headers(response: BaseResponse) -> BaseResponse:
        # The origins are read as each response goes, so a plugin plugged after this one still adds its own.
        return _add_security_headers(response, RESOURCE_ORIGINS.find(app))

    app.server.after_request(add_security_headers)


@dataclass
class ResourceOrigins:
    """
    Where a page may load pictures, media, fonts and data from besides dlboard itself (#622): what its CSP allows.

    Nothing else by default. Anyone who can log to a project chooses what its charts draw (a Plotly figure names its
    pictures and map tiles by URL), and a page that loaded them from anywhere would let them make the browser of everyone
    who opens it request a URL of their choosing. The browser refuses every such request, whatever asked for it, so no
    chart has to know every way a figure can name a URL. A plugin adds what its deployment needs.
    """

    origins: set[str] = field(default_factory=set[str])
    anywhere: bool = False


RESOURCE_ORIGINS: AppSlot[ResourceOrigins] = AppSlot("resource origins")


def allow_resources_from(app: Dash, url: str) -> None:
    """Let `app`'s pages load pictures, media, fonts and data from `url`'s origin (a tile server, a bucket)."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        msg = f"not an http(s) URL to allow resources from: {url!r}"
        raise ValueError(msg)
    RESOURCE_ORIGINS.setdefault(app, ResourceOrigins).origins.add(f"{parts.scheme}://{parts.netloc}")


def allow_resources_from_anywhere(app: Dash) -> None:
    """Let `app`'s pages load pictures, media, fonts and data from anywhere: a deployment that trusts what is logged."""
    RESOURCE_ORIGINS.setdefault(app, ResourceOrigins).anywhere = True


_FETCHES: Final = {
    "img-src": "'self' data: blob:",
    "media-src": "'self' data: blob:",
    "font-src": "'self' data:",
    "connect-src": "'self' data: blob:",
}
"""Each CSP directive of something a page fetches, and what it may always fetch from: dlboard, and what it makes itself."""


def content_security_policy(origins: ResourceOrigins | None) -> str:
    """
    Every page's CSP: never framed, and loading pictures, media, fonts and data only from `origins`.

    Scripts and styles are left alone: Dash writes its own inline, and nothing logged becomes one.
    """
    directives = ["frame-ancestors 'none'"]
    if origins is None or not origins.anywhere:
        extra = sorted(origins.origins) if origins is not None else list[str]()
        directives.extend(" ".join([name, sources, *extra]) for name, sources in _FETCHES.items())
    return "; ".join(directives)


def _add_security_headers(response: BaseResponse, origins: ResourceOrigins | None) -> BaseResponse:
    """
    Headers every response gets, regardless of auth provider.

    Defense in depth, not the primary control for any one of these -- the gate above, and
    `_artifact_download.py`'s own stricter CSP for a route that serves client-controlled bytes, are --
    except what the CSP lets a page load (`ResourceOrigins`), which is the one control for that.
    """
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Content-Security-Policy", content_security_policy(origins))
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response
