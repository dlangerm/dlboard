"""
Username/password sign-in, for hosting dlboard for other people without an external identity provider.

Swap it in for `anonymous` (see `dlboard.plugins.PASSWORD_AUTH`). It needs `DLBOARD_SECRET_KEY`,
like every identity-verifying provider, and is configured by `DLBOARD_PASSWORD_*` env vars (see
`PasswordSettings`). Its pages are plain server-rendered forms rather than Dash pages, so nothing
of the app itself is served to someone who hasn't signed in.

The first admin is made at `/setup` while the database has no users at all and
`DLBOARD_PASSWORD_FIRST_ADMIN_SETUP` is on -- the form asks for a setup token it logs, derived from
`DLBOARD_SECRET_KEY` -- or with `dlboard users set-password
<name> --admin`, or by naming them in `DLBOARD_ADMIN_USERS` before they sign up. Passwords are hashed
with scrypt; failed sign-ins are
throttled per username, per server process -- put a rate-limiting reverse proxy in front of any
deployment exposed to the internet.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Final, NamedTuple
from urllib.parse import quote

import pendulum
from flask import abort, redirect, render_template_string, request, session
from pydantic import PositiveInt
from pydantic_settings import BaseSettings, SettingsConfigDict
from structlog.stdlib import get_logger

from dlboard import models
from dlboard._telemetry import Attributes, attribute
from dlboard.serve import (
    AppSlot,
    AuthSettings,
    add_public_route,
    add_startup_check,
    get_auth_settings,
    get_current_user,
    get_system_data_store,
    relative_path,
    safe_next_path,
    set_auth_provider,
    sign_in,
    start_session,
)
from dlboard.serve.telemetry import AttributeKey, Counter, Unit

if TYPE_CHECKING:
    from dash import Dash
    from werkzeug.wrappers import Response

    from dlboard.models import DataStore, User

PASSWORD_ISSUER: Final = "password"

_log = get_logger(__name__)


class SignInOutcome(StrEnum):
    """How an attempt at the sign-in form ended."""

    SUCCESS = "success"
    WRONG_CREDENTIALS = "wrong_credentials"
    THROTTLED = "throttled"
    DISABLED = "disabled"


@dataclass(frozen=True, slots=True)
class _SignInAttributes(Attributes):
    outcome: SignInOutcome = attribute(AttributeKey.SIGN_IN_OUTCOME)


_SIGN_INS = Counter[_SignInAttributes](
    "dlboard.auth.sign_ins", Unit.ATTEMPTS, "Attempts at the password sign-in form."
)


class SignupPolicy(StrEnum):
    """Who may create an account."""

    ADMIN_CREATES = "admin_creates"
    """Nobody signs up: an admin creates every account (the admin page, or `dlboard users set-password`)."""

    APPROVAL = "approval"
    """Anyone can sign up, but the account stays disabled until an admin enables it."""

    OPEN = "open"
    """Anyone can sign up and start using the server straight away."""


class PasswordSettings(BaseSettings):
    """The password provider's settings, from `DLBOARD_PASSWORD_*` env vars."""

    model_config = SettingsConfigDict(env_prefix="DLBOARD_PASSWORD_")

    signup: SignupPolicy = SignupPolicy.ADMIN_CREATES
    min_length: PositiveInt = 12

    first_admin_setup: bool = False
    """Serve `/setup`, which makes the first admin on an empty database. Turn it on for that, then off again."""


# -- Hashing --------------------------------------------------------------------------------------

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1


def hash_password(password: str) -> str:
    """A salted scrypt hash of `password`, self-describing so its parameters can change later."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
    encode = base64.b64encode
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${encode(salt).decode()}${encode(digest).decode()}"


def verify_password(password: str, encoded: str) -> bool:
    """Whether `password` matches `encoded` (a `hash_password` result)."""
    _scheme, n, r, p, salt, digest = encoded.split("$")
    salt_bytes, expected = base64.b64decode(salt), base64.b64decode(digest)
    actual = hashlib.scrypt(
        password.encode(), salt=salt_bytes, n=int(n), r=int(r), p=int(p), dklen=len(expected)
    )
    return hmac.compare_digest(actual, expected)


_DECOY_HASH: Final = hash_password(secrets.token_urlsafe())
"""Checked against when a username doesn't exist, so a miss takes as long as a wrong password.

Hashed once at import: computing it lazily would make the first miss pay for two hashes, which is itself
a timing tell."""


def set_password(store: DataStore[...], user: User, password: str) -> User:
    """
    Set `user`'s password, signing them out of every existing session.

    The user is read again after the (slow, by design) hash: what an admin changed meanwhile, a disable say, is kept.
    """
    store.set_password_credential(
        models.PasswordCredential(user_id=user.id, password_hash=hash_password(password))
    )
    current = store.get_user(user.id) or user
    return store.update_user(current.model_copy(update={"session_epoch": current.session_epoch + 1}))


def create_or_reset_user(store: DataStore[...], username: str, password: str, *, admin: bool = False) -> User:
    """Create a password user (or reset an existing one's password), optionally making them an admin."""
    user = store.get_or_create_user(_principal(username))
    if admin and models.Scope.ALL not in user.scopes:
        user = store.update_user(user.model_copy(update={"scopes": [*user.scopes, models.Scope.ALL]}))
    return set_password(store, user, password)


def _principal(username: str) -> models.Principal:
    return models.Principal(issuer=PASSWORD_ISSUER, subject=username, username=username)


# -- Throttling -----------------------------------------------------------------------------------

_THROTTLE_SWEEP_FLOOR: Final = 1024
"""How many names the throttle holds before it first sweeps out the ones whose failures have aged out."""


class _Throttle:
    """Refuses a username's sign-ins for a while after too many recent failures."""

    max_failures: Final = 5
    window_seconds: Final = 15 * 60

    def __init__(self) -> None:
        self._failures: dict[str, list[float]] = {}
        self._sweep_at = _THROTTLE_SWEEP_FLOOR
        self._lock = threading.Lock()

    def _recent(self, username: str) -> list[float]:
        """
        `username`'s failures within the window.

        Only a name with some is kept: anyone can try a sign-in, and a name merely tried must not cost a worker memory.
        """
        cutoff = time.monotonic() - self.window_seconds
        recent = [t for t in self._failures.pop(username.lower(), []) if t > cutoff]
        if recent:
            self._failures[username.lower()] = recent
        return recent

    def locked(self, username: str) -> bool:
        with self._lock:
            return len(self._recent(username)) >= self.max_failures

    def fail(self, username: str) -> None:
        """Count a failed sign-in, forgetting every name whose failures have all aged out once there are twice as many."""
        with self._lock:
            self._failures[username.lower()] = [*self._recent(username), time.monotonic()]
            if len(self._failures) > self._sweep_at:
                cutoff = time.monotonic() - self.window_seconds
                self._failures = {name: times for name, times in self._failures.items() if times[-1] > cutoff}
                self._sweep_at = max(_THROTTLE_SWEEP_FLOOR, 2 * len(self._failures))

    def clear(self, username: str) -> None:
        with self._lock:
            self._failures.pop(username.lower(), None)


# Per app, not per process: every app gets its own (as every test building one does).
_THROTTLE: AppSlot[_Throttle] = AppSlot("password sign-in throttle")


# -- Pages ----------------------------------------------------------------------------------------


_PAGE: Final = Path(__file__).with_name("password_form.html").read_text()


class _Field(NamedTuple):
    name: str
    label: str
    input_type: str
    autocomplete: str


class _Footer(NamedTuple):
    text: str
    href: str
    link_text: str


_USERNAME: Final = _Field("username", "Username", "text", "username")
_PASSWORD: Final = _Field("password", "Password", "password", "current-password")
_NEW_PASSWORD: Final = _Field("password", "New password", "password", "new-password")
_CONFIRM: Final = _Field("confirm", "Confirm password", "password", "new-password")


def _csrf_token() -> str:
    token = session.get("csrf")
    if token is None:
        token = session["csrf"] = secrets.token_urlsafe(32)
    return str(token)


def _require_csrf() -> None:
    if not hmac.compare_digest(request.form.get("csrf", ""), _csrf_token()):
        abort(400)


@dataclass(frozen=True)
class _Form:
    """One of this provider's pages: a single form, re-rendered with an error or a message after a POST."""

    title: str
    fields: list[_Field]
    submit: str
    footer: _Footer | None = None

    def render(self, *, error: str | None = None, message: str | None = None) -> str:
        return render_template_string(
            _PAGE,
            title=self.title,
            fields=self.fields,
            submit=self.submit,
            footer=self.footer,
            error=error,
            message=message,
            csrf=_csrf_token(),
        )


def new_password_problem(password: str, confirm: str) -> str | None:
    """Why `password` can't be used, or `None` if it can."""
    if password != confirm:
        return "The passwords don't match."
    min_length = PasswordSettings().min_length
    if len(password) < min_length:
        return f"Use at least {min_length} characters."
    return None


def _login() -> str | Response:
    open_signup = PasswordSettings().signup is not SignupPolicy.ADMIN_CREATES
    form = _Form(
        "Sign in",
        [_USERNAME, _PASSWORD],
        "Sign in",
        _Footer("No account yet?", relative_path("/signup"), "Create one") if open_signup else None,
    )
    if request.method == "GET":
        return form.render()
    _require_csrf()
    username, password = request.form.get("username", "").strip(), request.form.get("password", "")
    throttle = _THROTTLE.get()
    if throttle.locked(username):
        _SIGN_INS.add(1, _SignInAttributes(outcome=SignInOutcome.THROTTLED))
        return form.render(error="Too many attempts. Try again later.")
    store = get_system_data_store()
    user = store.find_user(username)
    credential = store.get_password_credential(user.id) if user and user.issuer == PASSWORD_ISSUER else None
    matches = verify_password(
        password, credential.password_hash.get_secret_value() if credential else _DECOY_HASH
    )
    if credential is None or not matches:
        throttle.fail(username)
        _SIGN_INS.add(1, _SignInAttributes(outcome=SignInOutcome.WRONG_CREDENTIALS))
        return form.render(error="Wrong username or password.")
    signed_in = sign_in(store, _principal(username), get_auth_settings())
    if signed_in is None:
        _SIGN_INS.add(1, _SignInAttributes(outcome=SignInOutcome.DISABLED))
        return form.render(error="This account is disabled, or waiting for an admin to approve it.")
    throttle.clear(username)
    start_session(signed_in)
    _SIGN_INS.add(1, _SignInAttributes(outcome=SignInOutcome.SUCCESS))
    return redirect(safe_next_path(request.args.get("next")))


def _signup() -> str | Response:
    policy = PasswordSettings().signup
    if policy is SignupPolicy.ADMIN_CREATES:
        abort(404)
    form = _Form(
        "Create an account",
        [_USERNAME, _NEW_PASSWORD, _CONFIRM],
        "Create account",
        _Footer("Already have an account?", relative_path("/login"), "Sign in"),
    )
    if request.method == "GET":
        return form.render()
    _require_csrf()
    username, password = request.form.get("username", "").strip(), request.form.get("password", "")
    store = get_system_data_store()
    problem = new_password_problem(password, request.form.get("confirm", ""))
    if not username or store.find_user(username) is not None:
        problem = "That username isn't available."
    if problem is not None:
        return form.render(error=problem)
    user = store.get_or_create_user(_principal(username))
    if store.get_password_credential(user.id) is not None:  # an account already: theirs, untouched
        return form.render(error="That username isn't available.")
    # A signup racing this one, past the check above, is pending approval too (so disabled already), or open: either way
    # what decides whose account it is is the password, set once below.
    if policy is SignupPolicy.APPROVAL and user.disabled_at is None:
        # Disabled before it has a password: an account cut short in between can never be signed in to unapproved.
        user = store.update_user(user.model_copy(update={"disabled_at": pendulum.now(pendulum.UTC)}))
    credential = models.PasswordCredential(user_id=user.id, password_hash=hash_password(password))
    if not store.add_password_credential(credential):
        # Another signup took the name since the check above: its password is its own, never replaced by this one.
        return form.render(error="That username isn't available.")
    if policy is SignupPolicy.APPROVAL:
        return form.render(message="Account created. You can sign in once an admin approves it.")
    signed_in = sign_in(store, _principal(username), get_auth_settings())
    if signed_in is not None:
        start_session(signed_in)
    return redirect(relative_path("/"))


def _change_password() -> str | Response:
    form = _Form(
        "Change password",
        [_Field("current", "Current password", "password", "current-password"), _NEW_PASSWORD, _CONFIRM],
        "Change password",
        _Footer("", relative_path("/"), "Back to dlboard"),
    )
    if request.method == "GET":
        return form.render()
    _require_csrf()
    store, user = get_system_data_store(), get_current_user()
    credential = store.get_password_credential(user.id)
    if credential is None or not verify_password(
        request.form.get("current", ""), credential.password_hash.get_secret_value()
    ):
        return form.render(error="Your current password is wrong.")
    password = request.form.get("password", "")
    problem = new_password_problem(password, request.form.get("confirm", ""))
    if problem is not None:
        return form.render(error=problem)
    start_session(set_password(store, user, password))  # keeps this browser signed in; signs out the rest
    return form.render(message="Password changed.")


def _manage_users() -> str | Response:
    if not models.has_scope(get_current_user(), models.Scope.USER_MANAGE):
        abort(403)
    form = _Form(
        "Add a user or reset a password",
        [_USERNAME, _NEW_PASSWORD, _CONFIRM, _Field("admin", "Make them an admin", "checkbox", "off")],
        "Save",
        _Footer("", relative_path("/admin"), "Back to admin"),
    )
    if request.method == "GET":
        return form.render()
    _require_csrf()
    username, password = request.form.get("username", "").strip(), request.form.get("password", "")
    store = get_system_data_store()
    existing = store.find_user(username)
    problem = new_password_problem(password, request.form.get("confirm", ""))
    if not username or (existing is not None and existing.issuer != PASSWORD_ISSUER):
        problem = "That username belongs to a user who doesn't sign in with a password."
    if problem is not None:
        return form.render(error=problem)
    create_or_reset_user(store, username, password, admin=request.form.get("admin") == "on")
    return form.render(message=f"{'Password reset' if existing else 'User created'} for {username}.")


_SETUP_TOKEN_CONTEXT: Final = b"dlboard first admin setup"


def _setup_token(secret_key: str) -> str:
    """
    The token `/setup` asks for, derived from the session secret: every worker agrees on it without sharing state.

    It never changes, so it's only ever safe because `/setup` itself can never reopen (see `_SetupLatch`).
    """
    digest = hmac.digest(secret_key.encode(), _SETUP_TOKEN_CONTEXT, "sha256")
    return base64.b32encode(digest[:12]).decode()  # 12 bytes is exactly 20 base32 characters, no padding


class _SetupLatch:
    """
    Whether `/setup` may still make the first admin: only while the database has no users but dlboard's own.

    Its background tasks make those as it starts, and `get_users` lists only people.

    Deliberately not "no admin exists": admins can be demoted, and `DLBOARD_ADMIN_USERS` only grants
    `Scope.ALL` at sign-in, so a server with no `Scope.ALL` user isn't necessarily a fresh one. Users are
    never deleted, so once any exists `/setup` stays closed for good -- remembered here, so a closed
    `/setup` costs an unauthenticated caller nothing.
    """

    def __init__(self) -> None:
        self._closed = False

    def is_open(self, store: DataStore[...]) -> bool:
        if not self._closed:
            self._closed = bool(store.get_users(limit=1))
        return not self._closed


_SETUP: AppSlot[_SetupLatch] = AppSlot("first-admin setup latch")


def _refuse_setup_left_on(app: Dash) -> None:
    """Fail startup if `/setup` is switched on for a database it can never work on: it was left on by mistake."""
    if PasswordSettings().first_admin_setup and not _SETUP.get(app).is_open(get_system_data_store(app)):
        msg = (
            "DLBOARD_PASSWORD_FIRST_ADMIN_SETUP is on, but this database already has users, so /setup can "
            "never be used here. Turn it off -- admins add users from Admin -> Users, or with "
            "`dlboard users set-password`."
        )
        raise ValueError(msg)


def _setup() -> str | Response:
    if not PasswordSettings().first_admin_setup:
        abort(404)
    store = get_system_data_store()
    if not _SETUP.get().is_open(store):
        abort(404)
    secret = AuthSettings().secret_key
    if secret is None:  # the request gate refuses to start without one anyway
        abort(404)
    token = _setup_token(secret.get_secret_value())
    form = _Form(
        "Create the first admin",
        [
            _Field("setup_token", "Setup token (from the server log)", "text", "off"),
            _USERNAME,
            _NEW_PASSWORD,
            _CONFIRM,
        ],
        "Create admin",
    )
    if request.method == "GET":
        # Logged only while the database is empty, never at startup: a token in every startup log would
        # outlive the window it's good for in every log archive.
        _log.info("First-admin setup is open. Setup token: %s", token)
        return form.render()
    _require_csrf()
    if not hmac.compare_digest(request.form.get("setup_token", "").strip(), token):
        return form.render(error="Wrong setup token. Check the server log for it.")
    username, password = request.form.get("username", "").strip(), request.form.get("password", "")
    problem = new_password_problem(password, request.form.get("confirm", ""))
    if not username:
        problem = "Choose a username."
    if problem is not None:
        return form.render(error=problem)
    create_or_reset_user(store, username, password, admin=True)
    signed_in = sign_in(store, _principal(username), get_auth_settings())
    if signed_in is not None:
        start_session(signed_in)
    return redirect(relative_path("/"))


class PasswordAuthProvider:
    """Signs people in with a username and password, then keeps them signed in with a session."""

    display_name: ClassVar[str] = "Password"
    verifies_identity: ClassVar[bool] = True
    verifies_email: ClassVar[bool] = False

    @property
    def manage_url(self) -> str:
        """Where a signed-in user changes their own password."""
        return relative_path("/password")

    @property
    def admin_url(self) -> str:
        """Where an admin adds a user or resets someone's password."""
        return relative_path("/password/admin")

    def authenticate(self) -> None:
        """Only ever a session (started by the login form) -- never anything on the request itself."""

    def login_url(self, next_path: str) -> str:
        """The login form, returning to `next_path` once signed in."""
        return relative_path(f"/login?next={quote(next_path)}")

    def sign_out_url(self) -> None:
        """Nothing to sign out of but dlboard's own session."""

    @classmethod
    def get_or_create(cls) -> PasswordAuthProvider:
        """Initialize the provider. Stateless, so this is just construction."""
        return cls()


def plug(app: Dash) -> None:
    """Register the provider and its forms."""
    set_auth_provider(app, PasswordAuthProvider.get_or_create())
    _THROTTLE.set(app, _Throttle())
    add_public_route(app, "login", _login, ["GET", "POST"])
    add_public_route(app, "signup", _signup, ["GET", "POST"])
    _SETUP.set(app, _SetupLatch())
    add_public_route(app, "setup", _setup, ["GET", "POST"])
    add_startup_check(app, _refuse_setup_left_on)
    prefix = str(app.config.routes_pathname_prefix)  # pyrefly: ignore [unknown-argument-type]
    for rule, view in (("password", _change_password), ("password/admin", _manage_users)):
        app.server.add_url_rule(
            prefix + rule, endpoint=prefix + rule, view_func=view, methods=["GET", "POST"]
        )
