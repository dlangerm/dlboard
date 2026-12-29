"""
A dlboard user, and the `Principal` an `AuthProvider` resolves a caller to before it becomes one.

A user is keyed by `(issuer, subject)` -- who vouched for it, and that issuer's stable id for it --
never by `username` alone: two identity providers (or one IdP reassigning a display name) can
both present the same username, and keying on it would let one account silently take over the
other's projects. `username` stays unique too, as the human-facing handle a project member is
added by and a note names its author with.
"""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, Final

import pendulum
from pydantic import AwareDatetime, BaseModel, Field

from dlboard.models._ids import UserId
from dlboard.models._scopes import Scope

if TYPE_CHECKING:
    from typing_extensions import Self

UNVERIFIED_ISSUER: Final = "unverified"
"""The issuer of an identity nobody proved -- the anonymous provider's (see `Principal.unverified`)."""

SYSTEM_ISSUER: Final = "dlboard:system"
"""The issuer of dlboard's own background work (see `Principal.system`): no auth provider issues it."""


class UsernameTakenError(ValueError):
    """A new identity's username is already another identity's: someone must sign in under another, or an admin rename one."""


class Principal(BaseModel, frozen=True, extra="forbid"):
    """Who an `AuthProvider` says the in-flight caller is -- not yet a stored `User`."""

    issuer: str
    """Who vouched for this identity: `UNVERIFIED_ISSUER`, `"password"`, an OIDC issuer URL, ..."""

    subject: str
    """The issuer's stable id for this identity (an OIDC `sub`), unchanged across renames."""

    username: str
    """The human-facing handle a brand new user is created with."""

    email: str | None = None
    """The issuer's email for this identity, if it has one."""

    email_verified: bool = False
    """
    Whether the issuer says it checked they hold `email` (an OIDC `email_verified`): only then do invites to that
    address become theirs as they sign in (#821). A proxy's header, or a claim that doesn't say, is not.
    """

    groups: frozenset[str] = frozenset()
    """The issuer's groups for this identity (an IdP's `groups` claim), matched against group grants."""

    @classmethod
    def unverified(cls, username: str) -> Self:
        """An identity resolved best-effort, with nothing proving it -- attribution, not authentication."""
        return cls(issuer=UNVERIFIED_ISSUER, subject=username, username=username)

    @classmethod
    def system(cls, task: str) -> Self:
        """
        The dlboard server itself, doing `task` (retention, emptying the Trash): who that work is recorded as done by.

        No one signs in as one, and it is not a person: listing or searching users leaves it out.
        """
        return cls(issuer=SYSTEM_ISSUER, subject=task, username=f"dlboard:{task}")


class NewUser(BaseModel, frozen=True, extra="forbid"):
    """A user about to be created."""

    username: str
    """Human-facing handle, unique across every issuer."""

    issuer: str
    """See `Principal.issuer`."""

    subject: str
    """See `Principal.subject`. Unique together with `issuer` -- what a user is actually looked up by."""

    email: str | None = None
    """The issuer's email for this user, refreshed on every sign-in."""

    groups: list[str] = []
    """The issuer's groups for this user as of their last sign-in. See `Principal.groups`."""

    scopes: list[Scope] = []
    """Granted site-wide permissions. Empty by default: showing up under a new identity grants nothing."""

    admin_from_group: bool = False
    """
    Whether this user's `Scope.ALL` came from `DLBOARD_ADMIN_GROUPS` alone: then a sign-in without the group takes it
    away again. An admin made any other way (by name, by hand, the bootstrap admin) is kept.
    """

    signed_in_at: AwareDatetime | None = None
    """
    When this user last signed in through their auth provider (a browser, not a token), to the hour; `None` if never.

    With `DLBOARD_TOKEN_IDLE_DAYS` set, the tokens of a user who hasn't for that long stop working: someone the identity
    provider no longer lets in can't go on logging with a token made before.
    """

    created_at: AwareDatetime = Field(default_factory=lambda: pendulum.now(pendulum.UTC))
    """When this user was first seen."""

    session_epoch: int = Field(default_factory=lambda: secrets.randbits(31))
    """
    A session is only valid while its epoch matches this one, so bumping it signs the user out everywhere.

    It starts random, not at 0: a session cookie names a user id, and a recreated database hands the same
    ids out again -- a fixed starting epoch would let an old cookie sign in as whoever now holds its id.
    """

    @classmethod
    def from_principal(cls, principal: Principal) -> Self:
        """The user a never-before-seen `principal` is created as."""
        return cls(
            username=principal.username,
            issuer=principal.issuer,
            subject=principal.subject,
            email=principal.email,
            groups=sorted(principal.groups),
        )


class User(NewUser, frozen=True, extra="forbid"):
    """A user stored in the database."""

    id: UserId
    """The ID of the user."""

    disabled_at: AwareDatetime | None = None
    """When an admin disabled this user, if at all. A disabled user can't authenticate by any means."""

    disabled_by_provider: bool = False
    """
    Whether `disabled_at` is the identity provider's doing: it refused to renew their sign-in (they were removed from it,
    or from the app), so their tokens stopped (#822). A sign-in through the provider enables them again, since it let them
    in; one an admin disabled stays disabled.
    """
