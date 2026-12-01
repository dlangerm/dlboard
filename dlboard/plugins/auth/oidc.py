"""
Sign-in with an OpenID Connect identity provider (Okta, Entra ID, Google, Keycloak, ...), with no proxy in front (#882).

dlboard is the OIDC client itself. `/login` sends a signed-out browser to the provider (the authorization code flow, with
PKCE, and a `state` and a `nonce` kept in the signed session); `/oidc/callback` redeems the code the provider sends it
back with, verifies the ID token (its signature against the keys the provider publishes, its issuer, audience, expiry and
nonce) and starts a session for whom it names.

The provider owns who may sign in. A person's account is made the first time it names them, keyed by the issuer and
their `sub`, named by the username claim, with the groups its groups claim lists (refreshed at each sign-in) and no access
but what is shared with everyone or their groups. An API token still works on its own, so a training script needs no
browser sign-in.

Signing out ends dlboard's session, then sends the browser to the provider's own sign-out (its `end_session_endpoint`),
so the provider doesn't sign it straight back in on its next visit.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus
from typing import TYPE_CHECKING, Annotated, ClassVar, Final, Literal, NamedTuple, NoReturn, Self
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit

import jwt
import pendulum
import requests
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from flask import abort, redirect, request, session
from jwt.utils import base64url_encode
from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    HttpUrl,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    SecretStr,
    TypeAdapter,
    ValidationError,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from requests.auth import HTTPBasicAuth
from structlog.stdlib import get_logger
from werkzeug.exceptions import HTTPException

from dlboard.models import Principal, RefreshCredential
from dlboard.serve import (
    CommaSeparated,
    Task,
    TaskContext,
    add_public_route,
    disable_by_provider,
    get_auth_settings,
    get_system_data_store,
    register_task,
    relative_path,
    renew,
    safe_next_path,
    set_auth_provider,
    sign_in,
    start_session,
)

if TYPE_CHECKING:
    from collections.abc import Generator

    from dash import Dash
    from werkzeug.wrappers import Response

    from dlboard.models import DataStore, User
    from dlboard.serve import AuthSettings

_log = get_logger(__name__)

CALLBACK_PATH: Final = "/oidc/callback"
"""Where the provider sends a browser back to: the redirect URI to register with it, under the server's own address."""

_DISCOVERY_PATH: Final = "/.well-known/openid-configuration"
"""Where under its issuer a provider publishes its OpenID configuration (OpenID Connect Discovery 1.0, section 4)."""

_PENDING: Final = "oidc"
"""The session key a sign-in in flight is kept under, between `/login` and the callback."""

_ID_TOKEN: Final = "oidc_id_token"
"""The session key the ID token that signed a browser in is kept under, to name that sign-in when it signs out."""

_ID_TOKEN_HINT_MAX: Final = 2048
"""
The longest ID token kept for signing out: a session cookie holds about 4 KB in all, and a browser drops one that's more.

A longer one (someone in a great many groups) signs out naming the client alone, which most providers accept.
"""

_STATE_BYTES: Final = 32
"""Random bytes in a sign-in's `state` and `nonce`: each is a secret the callback must echo, so as long as a session key."""

_VERIFIER_BYTES: Final = 64
"""Random bytes in a PKCE code verifier: 86 characters once encoded, within RFC 7636's 43 to 128."""

_SIGNING_ALGORITHMS: Final = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
)
"""The ID token signatures believed: a public key's alone, never `none` or one made with the client secret."""

_REQUIRED_CLAIMS: Final = ["exp", "iat", "iss", "aud", "sub"]

_HTTP_URL: Final = TypeAdapter(HttpUrl)

_OFFLINE_ACCESS: Final = "offline_access"
"""The scope that asks for a refresh token (OpenID Connect Core 11), asked for when the provider lists it."""

_INVALID_GRANT: Final = "invalid_grant"
"""The token endpoint's refusal of a refresh token it will never renew (RFC 6749 5.2): the user is gone, or the app is."""

_SEALING_CONTEXT: Final = b"dlboard oidc refresh token\0"
"""Mixed into `DLBOARD_SECRET_KEY` for the key refresh tokens are sealed with, so it is no other use's key."""


class Scope(StrEnum):
    """A scope dlboard may ask the provider for."""

    OPENID = "openid"
    PROFILE = "profile"
    EMAIL = "email"
    GROUPS = "groups"
    """Okta's, and other providers', for the groups claim: ask for it where the claim only comes when asked for."""


class UsernameClaim(StrEnum):
    """The ID token claim a new account is named by."""

    PREFERRED_USERNAME = "preferred_username"
    EMAIL = "email"
    UPN = "upn"
    """Entra ID's user principal name (`alice@example.com`), in its v1 tokens."""
    SUB = "sub"


class GroupsClaim(StrEnum):
    """The ID token claim listing someone's groups."""

    GROUPS = "groups"
    ROLES = "roles"
    """Entra ID's app roles: the roles assigned to them in the app registration, instead of every group they're in."""


class _KeyUse(StrEnum):
    """What a published key is for (RFC 7517 4.2): only a signing key verifies an ID token."""

    SIGNATURE = "sig"
    ENCRYPTION = "enc"


class OidcSettings(BaseSettings):
    """`DLBOARD_OIDC_*`: which provider to sign people in with, as which client, and where it says who they are."""

    model_config = SettingsConfigDict(env_prefix="DLBOARD_OIDC_")

    # The two it can't do without are named by their variables, which is how a startup error names them.
    issuer: Annotated[HttpUrl, Field(validation_alias="DLBOARD_OIDC_ISSUER")]
    """
    The provider's issuer URL (`https://example.okta.com/oauth2/default`). Its OpenID configuration is read from
    `<issuer>/.well-known/openid-configuration`, and must name this same issuer. With a user's `sub`, what their account
    is known by, for good.
    """

    client_id: Annotated[str, Field(validation_alias="DLBOARD_OIDC_CLIENT_ID", min_length=1)]
    """The client id the provider gave dlboard: what every ID token must be addressed to."""

    client_secret: SecretStr | None = None
    """The client's secret, sent to the token endpoint (`client_secret_basic`). Unset for a public client (PKCE alone)."""

    scopes: CommaSeparated[list[Scope]] = [Scope.OPENID, Scope.PROFILE, Scope.EMAIL]
    """Comma-separated scopes asked for; `openid` is always among them."""

    username_claim: UsernameClaim = UsernameClaim.PREFERRED_USERNAME
    """The claim a new account is named by, shown in the app and matched by `DLBOARD_ADMIN_USERS`; else email, else `sub`."""

    groups_claim: GroupsClaim = GroupsClaim.GROUPS
    """The claim listing someone's groups, matched against group grants and `DLBOARD_ADMIN_GROUPS`."""

    redirect_url: HttpUrl | None = None
    """
    The callback URL to give the provider, when the one the request implies isn't what was registered with it.

    Unset, it is the request's own scheme and host with `/oidc/callback`: behind a proxy that terminates TLS, set
    `DLBOARD_TRUSTED_PROXIES` so that is the public `https://` address, or set this.
    """

    sign_out_at_provider: bool = True
    """
    Signing out of dlboard signs the browser out of the provider too, when it has an `end_session_endpoint`.

    Otherwise the provider, still signed in, signs the browser straight back in on its next visit.
    """

    post_sign_out_url: HttpUrl | None = None
    """
    Where the provider sends a browser back to once it has signed it out: register it with the provider.

    Unset, it is the app's front page on the request's own scheme and host, as for `redirect_url`.
    """

    timeout_seconds: PositiveFloat = 10
    """How long a request to the provider (its configuration, keys, or token endpoint) may take."""

    clock_skew_seconds: NonNegativeInt = 60
    """How far the provider's clock may be off this server's for an ID token's times to still be believed."""

    key_refresh_seconds: NonNegativeFloat = 60
    """How soon after fetching its keys a token signed by a key not among them may fetch them again (they rotated)."""

    recheck_hours: NonNegativeFloat = 24
    """
    How often the server asks the provider to renew each user's sign-in (with the refresh token it gave), to learn that it
    removed them, or changed their groups, without their signing in (#822). `0` never does.

    Only with a provider that offers `offline_access` (Okta, Entra ID, Keycloak; not Google), which is then asked for.
    """

    recheck_task_minutes: PositiveFloat = 60
    """How often the custodian looks for sign-ins due a renewal: one is renewed at most this late."""

    recheck_batch: PositiveInt = 100
    """
    How many sign-ins one batch renews, each a request to the provider, one at a time; the task rests between batches,
    to keep to its share of the database (`DLBOARD_CUSTODIAN_DUTY_CYCLE`).

    The batch decides how the renewals go out, not how many: each person is renewed once a `DLBOARD_OIDC_RECHECK_HOURS`
    (5000 people, about 3.5 a minute), and a run renews only those that came due since the last, spread out as their
    sign-ins were. A provider that answers too many (a 429) is not asked again before the next run.
    """

    @property
    def recheck_every(self) -> pendulum.Duration | None:
        """`recheck_hours`, as a duration; `None` when off."""
        return pendulum.duration(hours=self.recheck_hours) if self.recheck_hours else None

    @property
    def asked_scopes(self) -> str:
        """`scopes` as the authorization request sends them, `openid` first."""
        return " ".join([Scope.OPENID, *(scope for scope in self.scopes if scope is not Scope.OPENID)])


class _Discovery(BaseModel, frozen=True):
    """The parts of the provider's OpenID configuration this client uses."""

    issuer: str
    """Exactly as its ID tokens' `iss` says it: what they are checked against, and what accounts are known by."""
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    end_session_endpoint: str | None = None
    id_token_signing_alg_values_supported: list[str] = ["RS256"]
    scopes_supported: list[str] = []

    @property
    def renews(self) -> bool:
        """Whether it gives refresh tokens to a client that asks for `offline_access`."""
        return _OFFLINE_ACCESS in self.scopes_supported


class _ProviderQuery(BaseModel, frozen=True):
    """Parameters dlboard sends a browser to one of the provider's endpoints with."""

    def at(self, endpoint: str) -> str:
        """`endpoint`, asked with these parameters after any query it already has."""
        parts = urlsplit(endpoint)
        query = urlencode([*parse_qsl(parts.query), *self.model_dump(exclude_none=True).items()])
        return urlunsplit(parts._replace(query=query))


class _AuthorizationRequest(_ProviderQuery, frozen=True):
    """What `/login` sends a browser to the provider's authorization endpoint with (OpenID Connect Core 3.1.2.1)."""

    response_type: Literal["code"] = "code"
    client_id: str
    redirect_uri: str
    scope: str
    state: str
    nonce: str
    code_challenge: str
    code_challenge_method: Literal["S256"] = "S256"


class _EndSessionRequest(_ProviderQuery, frozen=True):
    """What signing out sends a browser to the provider's end-session endpoint with (RP-Initiated Logout 1.0, 2)."""

    client_id: str
    post_logout_redirect_uri: str
    id_token_hint: str | None = None
    """The ID token that signed this browser in, naming the sign-in to end; Okta requires it, most providers prefer it."""


class _PendingSignIn(BaseModel, frozen=True, extra="forbid"):
    """A sign-in sent to the provider and not back yet: what its callback must match, and where it goes after."""

    state: str = Field(default_factory=lambda: secrets.token_urlsafe(_STATE_BYTES))
    nonce: str = Field(default_factory=lambda: secrets.token_urlsafe(_STATE_BYTES))
    verifier: str = Field(default_factory=lambda: secrets.token_urlsafe(_VERIFIER_BYTES))
    redirect_uri: str
    next_path: str

    @property
    def code_challenge(self) -> str:
        """
        The PKCE challenge for `verifier` (RFC 7636 4.2, `S256`): its SHA-256, base64url-encoded without padding.

        The provider hands out the ID token only for the verifier itself, so a code stolen on its way back (a leaked
        redirect, a malicious browser extension) is no use to anyone but this sign-in: RFC 9700 asks every client to
        use it, and a public client (no `DLBOARD_OIDC_CLIENT_SECRET`) has nothing else.
        """
        return base64url_encode(hashlib.sha256(self.verifier.encode()).digest()).decode()


class _OAuthRefusal(BaseModel, frozen=True):
    """An OAuth error answer (RFC 6749 4.1.2.1, 5.2): what went wrong (`access_denied`, `invalid_grant`, ...)."""

    error: str = ""
    error_description: str = ""

    @property
    def described(self) -> str:
        return self.error_description or self.error

    @classmethod
    def of(cls, response: requests.Response) -> Self:
        """The error `response` (a refusal from the token endpoint) says, or its status if it says none."""
        try:
            return cls.model_validate_json(response.content)
        except ValidationError:
            return cls(error=f"HTTP {response.status_code}")


class _Callback(_OAuthRefusal, frozen=True):
    """What the provider sends a browser back with: a code to redeem, or why it didn't sign them in."""

    state: str = ""
    code: str = ""


class _Grant(BaseModel, frozen=True):
    """What the token endpoint is sent: a grant, from this client."""

    client_id: str | None = None
    """Sent only by a public client: a confidential one names itself in its Basic credentials instead."""


class _CodeGrant(_Grant, frozen=True):
    """A code to redeem (RFC 6749 4.1.3, RFC 7636 4.5)."""

    grant_type: Literal["authorization_code"] = "authorization_code"
    code: str
    redirect_uri: str
    code_verifier: str


class _RefreshGrant(_Grant, frozen=True):
    """A sign-in to renew (RFC 6749 6)."""

    grant_type: Literal["refresh_token"] = "refresh_token"
    refresh_token: str


class _TokenResponse(BaseModel, frozen=True):
    """What a redeemed code gives: the ID token, and a refresh token if `offline_access` was granted."""

    id_token: str
    refresh_token: str | None = None


class _RenewedTokens(BaseModel, frozen=True):
    """What a renewed sign-in gives: an ID token as of now (most providers send one), and the refresh token to use next."""

    id_token: str | None = None
    refresh_token: str | None = None


class _Recheck(StrEnum):
    """What renewing one user's sign-in came to: a task's report, and the test's."""

    RENEWED = "renewed"
    REMOVED = "removed"
    """The provider refused (`invalid_grant`): it removed them, or from the app. They are disabled."""
    UNREACHABLE = "unreachable"
    """The provider couldn't be asked, or answered with nonsense: tried again on the next run."""
    FORGOTTEN = "forgotten"
    """The token can't be read back (`DLBOARD_SECRET_KEY` changed) or names no user of this provider: let go of."""


class _OidcTask(StrEnum):
    RECHECK = "oidc_recheck"


class _Renewal(NamedTuple):
    """A renewed sign-in: the tokens it gave, and whom its ID token names, if it gave one."""

    tokens: _RenewedTokens
    principal: Principal | None


class _UnrenewedError(RuntimeError):
    """The provider didn't renew a sign-in, and didn't refuse it for good either: asked again next time."""


@dataclass(frozen=True)
class _Sealer:
    """
    Encrypts a refresh token to store it, with a key derived from `DLBOARD_SECRET_KEY`, and decrypts it to use it.

    Decrypts with a key `DLBOARD_SECRET_KEY_FALLBACKS` names too, so changing the secret key loses no refresh token: each
    is sealed again with the new key at its next renewal (`OidcAuthProvider.recheck`).
    """

    fernet: MultiFernet

    @classmethod
    def of(cls, settings: AuthSettings) -> Self | None:
        """The sealer `settings`' secret keys make, the first sealing; `None` without a secret key."""
        if settings.secret_key is None:
            return None
        keys = [settings.secret_key, *settings.secret_key_fallbacks]
        return cls(MultiFernet([Fernet(_sealing_key(key)) for key in keys]))

    def seal(self, token: str) -> str:
        return self.fernet.encrypt(token.encode()).decode()

    def open(self, sealed: str) -> str | None:
        """The token `sealed` holds, or `None` if no key it knows sealed it (the secret key changed, with no fallback)."""
        try:
            return self.fernet.decrypt(sealed.encode()).decode()
        except InvalidToken:
            return None


def _sealing_key(secret_key: SecretStr) -> bytes:
    """The Fernet key derived from `secret_key`: its own, so that no other use of the secret key is this one's key."""
    digest = hashlib.sha256(_SEALING_CONTEXT + secret_key.get_secret_value().encode()).digest()
    return base64.urlsafe_b64encode(digest)


class _JoseHeader(BaseModel, frozen=True):
    """An ID token's header, read before its signature is checked only to pick the key and algorithm to check it with."""

    alg: str
    kid: str | None = None


def _listed(value: object) -> object:  # dlboard-ignore[forbid-string-ignore] -- a before-validator's input
    """A claim with a single group as a plain string (some providers do that) as a list of the one."""
    return [value] if isinstance(value, str) else value


class _IdToken(BaseModel, frozen=True):
    """The claims of a verified ID token this client reads."""

    sub: Annotated[str, Field(min_length=1)]
    aud: str | list[str]
    nonce: str = ""
    azp: str | None = None
    email: str | None = None
    email_verified: bool = False
    """Whether the provider checked they hold `email`: what an invite to it is taken up by (#821). Entra ID never says."""
    preferred_username: str | None = None
    upn: str | None = None
    groups: Annotated[list[str], BeforeValidator(_listed)] = []
    roles: Annotated[list[str], BeforeValidator(_listed)] = []

    def username(self, claim: UsernameClaim) -> str:
        """The name `claim` gives, else their email, else their `sub`."""
        match claim:
            case UsernameClaim.PREFERRED_USERNAME:
                named = self.preferred_username
            case UsernameClaim.EMAIL:
                named = self.email
            case UsernameClaim.UPN:
                named = self.upn
            case UsernameClaim.SUB:
                named = self.sub
        return named or self.email or self.sub

    def group_names(self, claim: GroupsClaim) -> frozenset[str]:
        match claim:
            case GroupsClaim.GROUPS:
                return frozenset(self.groups)
            case GroupsClaim.ROLES:
                return frozenset(self.roles)


@dataclass(frozen=True)
class _PublishedKeys:
    """The provider's signing keys, as fetched from its `jwks_uri` at `fetched_at` (`time.monotonic()`)."""

    fetched_at: float
    keys: tuple[jwt.PyJWK, ...]

    def find(self, kid: str | None) -> jwt.PyJWK | None:
        """The key `kid` names; with no `kid`, the provider's one key, if it has only one."""
        if kid is None:
            return self.keys[0] if len(self.keys) == 1 else None
        return next((key for key in self.keys if key.key_id == kid), None)


def _refuse(status: HTTPStatus, why: str) -> NoReturn:
    _log.warning("OIDC sign-in refused: %s", why)
    abort(status, why)


@contextmanager
def _from_the_provider(what: str, *nonsense: type[Exception]) -> Generator[None]:
    """Turn the provider failing to answer `what`, or answering it with nonsense, into a 502 saying so."""
    try:
        yield
    except (requests.RequestException, ValidationError, *nonsense) as failed:
        _log.warning("OIDC: couldn't get %s from the identity provider: %s", what, failed)
        abort(
            HTTPStatus.BAD_GATEWAY,
            f"Couldn't get {what} from the identity provider. Try again, or contact your administrator.",
        )


def _body(response: requests.Response) -> bytes:
    """`response`'s body, if it is an answer and not an error."""
    response.raise_for_status()
    return response.content


def _own_url(path: str) -> str:
    """`path` on this server, at the address the request came to."""
    return urljoin(request.host_url, relative_path(path))


class OidcAuthProvider:
    """Signs people in with an OpenID Connect provider, then keeps them signed in with a session."""

    display_name: ClassVar[str] = "Single sign-on"
    verifies_identity: ClassVar[bool] = True
    verifies_email: ClassVar[bool] = True

    def __init__(self, settings: OidcSettings) -> None:
        """Sign people in with the provider `settings` names; its configuration and keys are fetched when first needed."""
        self._settings = settings
        self._discovery: _Discovery | None = None
        self._keys: _PublishedKeys | None = None

    @property
    def recheck_every(self) -> pendulum.Duration | None:
        """How often each sign-in is renewed (`DLBOARD_OIDC_RECHECK_HOURS`), or `None` if never."""
        return self._settings.recheck_every

    @property
    def recheck_task_every(self) -> pendulum.Duration | None:
        """How often the task looks for sign-ins due a renewal (`DLBOARD_OIDC_RECHECK_TASK_MINUTES`); `None` if never."""
        if self._settings.recheck_every is None:
            return None
        return pendulum.duration(minutes=self._settings.recheck_task_minutes)

    @property
    def manage_url(self) -> str | None:
        """Nothing to manage here: the identity provider owns sign-in."""
        return None

    @property
    def admin_url(self) -> str | None:
        """Users come from the identity provider, not from dlboard's admin page."""
        return None

    def authenticate(self) -> None:
        """Only ever a session (started by the callback) -- never anything on the request itself."""

    def login_url(self, next_path: str) -> str:
        """`/login`, which sends the browser on to the provider, returning to `next_path` once signed in."""
        return relative_path(f"/login?next={quote(next_path)}")

    def _discovered(self) -> _Discovery:
        """The provider's OpenID configuration, fetched once per process; one naming another issuer is refused."""
        if self._discovery is None:
            issuer = self._settings.issuer
            with _from_the_provider("its OpenID configuration"):
                # Discovery 1.0 section 4: the issuer less any trailing slash, then the well-known path.
                url = str(issuer).rstrip("/") + _DISCOVERY_PATH
                response = requests.get(url, timeout=self._settings.timeout_seconds)
                discovery = _Discovery.model_validate_json(_body(response))
                calls_itself = _HTTP_URL.validate_python(discovery.issuer)
            if calls_itself != issuer:
                _refuse(
                    HTTPStatus.BAD_GATEWAY,
                    f"The identity provider calls itself {discovery.issuer!r}: set DLBOARD_OIDC_ISSUER to that",
                )
            self._discovery = discovery
        return self._discovery

    def _signing_key(self, kid: str | None) -> jwt.PyJWK:
        """The provider's key `kid` names, fetching its keys again if it's new to this process (they rotated)."""
        keys = self._keys
        refresh_after = self._settings.key_refresh_seconds
        if keys is None or (keys.find(kid) is None and time.monotonic() - keys.fetched_at >= refresh_after):
            with _from_the_provider("its signing keys", jwt.PyJWKSetError):
                response = requests.get(self._discovered().jwks_uri, timeout=self._settings.timeout_seconds)
                published = jwt.PyJWKSet.from_json(_body(response).decode()).keys
            signing = tuple(key for key in published if key.public_key_use != _KeyUse.ENCRYPTION)
            keys = self._keys = _PublishedKeys(fetched_at=time.monotonic(), keys=signing)
        if (key := keys.find(kid)) is None:
            _refuse(
                HTTPStatus.BAD_REQUEST,
                "The ID token is signed with a key the identity provider doesn't publish",
            )
        return key

    def start_sign_in(self) -> Response:
        """`/login`: send the browser to the provider, remembering what its answer must match."""
        settings = self._settings
        discovery = self._discovered()
        redirect_uri = str(settings.redirect_url) if settings.redirect_url else _own_url(CALLBACK_PATH)
        pending = _PendingSignIn(
            redirect_uri=redirect_uri, next_path=safe_next_path(request.args.get("next"))
        )
        session[_PENDING] = pending.model_dump()
        renewing = settings.recheck_every is not None and discovery.renews
        asked = _AuthorizationRequest(
            client_id=settings.client_id,
            redirect_uri=pending.redirect_uri,
            scope=f"{settings.asked_scopes} {_OFFLINE_ACCESS}" if renewing else settings.asked_scopes,
            state=pending.state,
            nonce=pending.nonce,
            code_challenge=pending.code_challenge,
        )
        return redirect(asked.at(discovery.authorization_endpoint))

    def finish_sign_in(self) -> Response:
        """`/oidc/callback`: redeem the provider's code, verify the ID token it gives, and sign in whom it names."""
        answer = _Callback.model_validate(request.args.to_dict())
        stored = session.pop(_PENDING, None)
        try:
            pending = None if stored is None else _PendingSignIn.model_validate(stored)
        except ValidationError:
            pending = None
        if answer.error:
            _refuse(HTTPStatus.FORBIDDEN, f"The identity provider didn't sign you in: {answer.described}")
        if pending is None or not hmac.compare_digest(answer.state, pending.state):
            _refuse(
                HTTPStatus.BAD_REQUEST, "This sign-in expired, or was started in another tab. Sign in again."
            )
        tokens = self._redeemed(pending, answer.code)
        store, auth_settings = get_system_data_store(), get_auth_settings()
        user = sign_in(store, self._verified(tokens.id_token, pending.nonce), auth_settings)
        if user is None:
            _refuse(HTTPStatus.FORBIDDEN, "This account is disabled. Contact your administrator.")
        start_session(user)
        if len(tokens.id_token) <= _ID_TOKEN_HINT_MAX:
            session[_ID_TOKEN] = tokens.id_token
        sealer = _Sealer.of(auth_settings)
        if tokens.refresh_token is not None and sealer is not None:
            sealed = sealer.seal(tokens.refresh_token)
            store.set_refresh_credential(RefreshCredential(user_id=user.id, encrypted_token=sealed))
        return redirect(pending.next_path)

    def sign_out_url(self) -> str | None:
        """
        The provider's `end_session_endpoint`, naming this browser's sign-in, to come back to the app from.

        `None`, to sign out of dlboard alone, if `DLBOARD_OIDC_SIGN_OUT_AT_PROVIDER` is off, the provider has no such
        endpoint, or it can't be reached: signing out of dlboard must never fail for want of the provider.
        """
        settings = self._settings
        if not settings.sign_out_at_provider:
            return None
        try:
            end_session = self._discovered().end_session_endpoint
        except HTTPException as unavailable:
            _log.warning("OIDC: signing out of dlboard alone: %s", unavailable.description)
            return None
        if end_session is None:
            return None
        asked = _EndSessionRequest(
            client_id=settings.client_id,
            post_logout_redirect_uri=str(settings.post_sign_out_url or _own_url("/")),
            id_token_hint=session.get(_ID_TOKEN),
        )
        return asked.at(end_session)

    def _ask_for_tokens(self, grant: _Grant) -> requests.Response:
        """The token endpoint's answer to `grant`, from this client: a confidential one names itself in Basic credentials."""
        settings = self._settings
        secret = settings.client_secret
        if secret is None:
            grant = grant.model_copy(update={"client_id": settings.client_id})
        # RFC 6749 2.3.1: each half of the Basic credentials is form-encoded first.
        auth = (
            None
            if secret is None
            else HTTPBasicAuth(quote(settings.client_id, safe=""), quote(secret.get_secret_value(), safe=""))
        )
        return requests.post(
            self._discovered().token_endpoint,
            data=grant.model_dump(exclude_none=True),
            auth=auth,
            timeout=settings.timeout_seconds,
        )

    def _redeemed(self, pending: _PendingSignIn, code: str) -> _TokenResponse:
        """The tokens the provider's token endpoint gives for `code`."""
        grant = _CodeGrant(code=code, redirect_uri=pending.redirect_uri, code_verifier=pending.verifier)
        with _from_the_provider("an ID token"):
            response = self._ask_for_tokens(grant)
            if not response.ok:
                # It says what to fix (a wrong secret, an expired code) and holds no secret itself.
                _log.warning("OIDC token endpoint refused the code: %s", _OAuthRefusal.of(response).described)
            return _TokenResponse.model_validate_json(_body(response))

    def _renewal(self, refresh_token: str, user: User) -> _Renewal | None:
        """
        What the provider says to renewing `user`'s sign-in with `refresh_token`: `None` if it refused for good.

        Raises `_UnrenewedError` (or what asking it raises) if it neither renewed it nor refused it for good.
        """
        response = self._ask_for_tokens(_RefreshGrant(refresh_token=refresh_token))
        if not response.ok:
            refusal = _OAuthRefusal.of(response)
            if refusal.error == _INVALID_GRANT:
                return None
            raise _UnrenewedError(refusal.described)
        tokens = _RenewedTokens.model_validate_json(response.content)
        principal = None if tokens.id_token is None else self._verified(tokens.id_token, None)
        if principal is not None and (principal.issuer, principal.subject) != (user.issuer, user.subject):
            msg = "the renewed ID token names someone else"
            raise _UnrenewedError(msg)
        return _Renewal(tokens, principal)

    def recheck(
        self,
        store: DataStore[...],
        credential: RefreshCredential,
        sealer: _Sealer,
        auth_settings: AuthSettings,
    ) -> _Recheck:
        """
        Ask the provider to renew the sign-in `credential` holds, and act on its answer (#822).

        Refused (`invalid_grant`): the provider removed them, so they are disabled, as the provider's doing, and their
        tokens stop. Renewed: the ID token it gives (most do) is checked as at sign-in, and their email, groups and
        configured admin follow it. Not asked (the provider down, or answering with nonsense): tried again next time.
        """
        user = store.get_user(credential.user_id)
        refresh_token = sealer.open(credential.encrypted_token.get_secret_value())
        if user is None or refresh_token is None:
            if refresh_token is None:
                _log.warning(
                    "OIDC: user %s's refresh token can't be read back (DLBOARD_SECRET_KEY changed?): they are not "
                    "asked about again until they next sign in",
                    credential.user_id,
                )
            store.delete_refresh_credential(credential.user_id)
            return _Recheck.FORGOTTEN
        asked = credential.model_copy(update={"checked_at": pendulum.now(pendulum.UTC)})
        try:
            renewal = self._renewal(refresh_token, user)
        except (requests.RequestException, ValidationError, HTTPException, _UnrenewedError) as failed:
            # Noted as asked all the same, so that one the provider keeps refusing waits its turn like the rest.
            _log.warning("OIDC: couldn't renew user %s's sign-in: %s", user.id, failed)
            store.set_refresh_credential(asked)
            return _Recheck.UNREACHABLE
        if renewal is None:
            disable_by_provider(store, user)
            store.delete_refresh_credential(user.id)
            return _Recheck.REMOVED
        if renewal.principal is not None:
            renew(store, renewal.principal, auth_settings)
        # Sealed again whether or not it rotated (then the old one is spent): with the newest key, once it changed.
        sealed = SecretStr(sealer.seal(renewal.tokens.refresh_token or refresh_token))
        asked = asked.model_copy(update={"encrypted_token": sealed})
        store.set_refresh_credential(asked)
        return _Recheck.RENEWED

    def recheck_sign_ins(self, ctx: TaskContext) -> None:
        """
        The task: renew every sign-in not renewed for `DLBOARD_OIDC_RECHECK_HOURS`, a batch at a time (#822).

        Stops at the first one the provider couldn't be asked about: it is likely down, and the next run tries again.
        """
        every, auth_settings = self._settings.recheck_every, get_auth_settings(ctx.app)
        sealer = _Sealer.of(auth_settings)
        if every is None or sealer is None:
            return
        store = get_system_data_store(ctx.app)
        due_before = pendulum.now(pendulum.UTC) - every
        outcomes = Counter[_Recheck]()
        while not ctx.should_stop():
            with ctx.batch():
                due = store.refresh_credentials_due(due_before, limit=self._settings.recheck_batch)
                batch = [self.recheck(store, credential, sealer, auth_settings) for credential in due]
            outcomes.update(batch)
            if len(due) < self._settings.recheck_batch or _Recheck.UNREACHABLE in batch:
                break
        ctx.report(**{str(outcome): count for outcome, count in outcomes.items()})

    def _verified(self, id_token: str, nonce: str | None) -> Principal:
        """
        Whom `id_token` names, once its signature, issuer, audience, times and `nonce` all check out.

        A renewed sign-in's ID token answers no sign-in of this browser's: it is checked with no `nonce` (`None`).
        """
        settings = self._settings
        discovery = self._discovered()
        try:
            header = _JoseHeader.model_validate(jwt.get_unverified_header(id_token))
            if header.alg not in _SIGNING_ALGORITHMS.intersection(
                discovery.id_token_signing_alg_values_supported
            ):
                _refuse(
                    HTTPStatus.BAD_REQUEST,
                    f"The ID token is signed with {header.alg!r}, which isn't believed",
                )
            claims = _IdToken.model_validate(
                jwt.decode(
                    id_token,
                    self._signing_key(header.kid).key,
                    algorithms=[header.alg],
                    audience=settings.client_id,
                    issuer=discovery.issuer,
                    leeway=settings.clock_skew_seconds,
                    options={"require": _REQUIRED_CLAIMS},
                )
            )
        except (jwt.InvalidTokenError, ValidationError) as invalid:
            _refuse(HTTPStatus.BAD_REQUEST, f"The identity provider's ID token didn't check out: {invalid}")
        if nonce is not None and not hmac.compare_digest(claims.nonce, nonce):
            _refuse(HTTPStatus.BAD_REQUEST, "The ID token was issued for another sign-in")
        if isinstance(claims.aud, list) and len(claims.aud) > 1 and claims.azp != settings.client_id:
            _refuse(HTTPStatus.BAD_REQUEST, "The ID token was issued to another client")
        return Principal(
            issuer=discovery.issuer,
            subject=claims.sub,
            username=claims.username(settings.username_claim),
            email=claims.email,
            email_verified=claims.email_verified,
            groups=claims.group_names(settings.groups_claim),
        )

    @classmethod
    def get_or_create(cls) -> OidcAuthProvider:
        """Read `DLBOARD_OIDC_*`: a missing or malformed issuer, or a missing client id, fails startup, naming it."""
        return cls(OidcSettings())


def plug(app: Dash) -> None:
    """Make the provider `DLBOARD_OIDC_*` names `app`'s, with the two routes a signed-out browser signs in through."""
    provider = OidcAuthProvider.get_or_create()
    set_auth_provider(app, provider)
    add_public_route(app, "login", provider.start_sign_in, ["GET"])
    add_public_route(app, CALLBACK_PATH.lstrip("/"), provider.finish_sign_in, ["GET"])
    if (looks_every := provider.recheck_task_every) is not None:
        register_task(
            app, Task(name=_OidcTask.RECHECK, run_once=provider.recheck_sign_ins, every=looks_every)
        )
