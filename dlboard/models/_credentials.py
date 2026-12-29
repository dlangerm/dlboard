"""
Stored credentials: API tokens, password hashes and refresh tokens.

API tokens are for training scripts, password hashes for the password provider, refresh tokens for an OIDC provider.
Never a secret as it is: a token's secret half and a password are hashed, a refresh token (which must be sent back) is
encrypted. A token's secret half is shown to its owner once, at creation.
Kept out of `User` entirely, so a `User` handed to any page or callback can never carry one.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, NamedTuple

import pendulum
from pydantic import AwareDatetime, BaseModel, Field, PlainSerializer, SecretStr

from dlboard.models._ids import RunId, UserId

if TYPE_CHECKING:
    from dlboard.models._user import User

StoredSecret = Annotated[
    SecretStr, PlainSerializer(lambda secret: secret.get_secret_value(), return_type=str, when_used="json")
]
"""
A credential the database keeps as it is (a hash, or a token already encrypted), hidden from `repr`, logs and errors.

Written out as itself only where a model is dumped as JSON, which is how a row is written (`sql.row_values`).
"""


class NewApiToken(BaseModel, frozen=True, extra="forbid"):
    """An API token about to be stored."""

    user_id: UserId
    """Who the token authenticates as."""

    name: str
    """The owner's label for it, e.g. "cluster jobs"."""

    token_id: str
    """The public, unique half of the token, used to look it up."""

    secret_hash: str
    """SHA-256 of the secret half. The secret is random and high-entropy, so a slow hash buys nothing."""

    created_at: AwareDatetime = Field(default_factory=lambda: pendulum.now(pendulum.UTC))

    expires_at: AwareDatetime | None = None
    """When the token stops working, or `None` for never."""

    run_id: RunId | None = None
    """
    The one run a run token logs to, or `None` for a full token.

    A run token is minted with a full token or a session for a job to carry (#718). It reaches only a run client's own
    calls (`allow_run_tokens`), each only for this run (`AuthorizingDataStore`), and always expires.
    """


class ApiToken(NewApiToken, frozen=True, extra="forbid"):
    """An API token stored in the database."""

    id: int

    last_used_at: AwareDatetime | None = None
    """Roughly when the token last authenticated a request (updated at most once a minute)."""

    revoked_at: AwareDatetime | None = None
    """When the token was revoked, if at all."""


class HeldApiToken(NamedTuple):
    """An API token and the user it authenticates as, read together: the request gate needs both on every request."""

    token: ApiToken
    user: User


class RefreshCredential(BaseModel, frozen=True, extra="forbid"):
    """
    A user's refresh token from their identity provider, encrypted: what the server renews their sign-in with (#822).

    Renewing it is how the server learns the provider removed them, or changed their groups, without their signing in.
    """

    id: int | None = None
    user_id: UserId
    encrypted_token: StoredSecret
    """The refresh token, encrypted with a key from `DLBOARD_SECRET_KEY`: never stored as it is."""
    checked_at: AwareDatetime = Field(default_factory=lambda: pendulum.now(pendulum.UTC))
    """When the provider was last asked to renew it (or first gave it): the longest unasked are asked first."""


class PasswordCredential(BaseModel, frozen=True, extra="forbid"):
    """A user's password hash."""

    id: int | None = None
    user_id: UserId
    password_hash: StoredSecret
    updated_at: AwareDatetime = Field(default_factory=lambda: pendulum.now(pendulum.UTC))
