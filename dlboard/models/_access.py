"""
Project-level access: who may see or change a project and everything under it.

Experiments, runs, artifacts, metrics, views, and notes all inherit their project's access --
there are no per-experiment grants. Site-wide powers (purge, the audit log, user management) are
`Scope`s on the `User` instead, and a `Scope.ALL` admin implicitly has `ProjectRole.OWNER` everywhere.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

import pendulum
from pydantic import AfterValidator, AwareDatetime, BaseModel, EmailStr, Field, model_validator

from dlboard._compat import StrEnum
from dlboard.models._ids import ProjectId, UserId

if TYPE_CHECKING:
    from typing_extensions import Self


class ProjectRole(StrEnum):
    """A role on one project. Ordered: each role can do everything the ones before it can."""

    VIEWER = "viewer"
    """Read everything; post notes and save personal views."""

    EDITOR = "editor"
    """Log runs/metrics/artifacts, create experiments, edit the shared layout, soft-delete within the project."""

    OWNER = "owner"
    """Manage members and `Project.everyone_role`, rename or delete the project itself."""

    def includes(self, other: ProjectRole) -> bool:
        """Whether this role grants at least everything `other` does."""
        order = list(ProjectRole)
        return order.index(self) >= order.index(other)


class NewProjectGrant(BaseModel, frozen=True, extra="forbid"):
    """A role on a project, granted to exactly one user or one IdP group."""

    project_id: ProjectId
    role: ProjectRole
    user_id: UserId | None = None
    """The user this grants `role` to, or `None` for a group grant."""

    group: str | None = None
    """The IdP group (see `Principal.groups`) whose members this grants `role` to, or `None` for a user grant."""

    created_at: AwareDatetime = Field(default_factory=lambda: pendulum.now(pendulum.UTC))

    @model_validator(mode="after")
    def _exactly_one_grantee(self) -> Self:
        if (self.user_id is None) == (self.group is None):
            msg = "A grant names exactly one of `user_id` or `group`"
            raise ValueError(msg)
        return self


class ProjectGrant(NewProjectGrant, frozen=True, extra="forbid"):
    """A grant stored in the database."""

    id: int


InviteEmail = Annotated[EmailStr, AfterValidator(str.lower)]
"""
An email address an invite waits for, lowercased: an identity provider's verified email is matched against it, in any case.

`EmailStr` only checks its form (no DNS lookup): whether anyone holds it is the identity provider's to say.
"""


class NewProjectInvite(BaseModel, frozen=True, extra="forbid"):
    """
    A role on a project, waiting for whoever first signs in with `email`, verified by their identity provider (#821).

    It becomes a grant to them at that sign-in, and is gone. Until `expires_at`: an address can pass to someone else.
    """

    project_id: ProjectId
    email: InviteEmail
    role: ProjectRole
    invited_by: UserId | None = None
    """Who invited them: the owner who shared the project."""
    created_at: AwareDatetime = Field(default_factory=lambda: pendulum.now(pendulum.UTC))
    expires_at: AwareDatetime

    def grant_to(self, user_id: UserId) -> NewProjectGrant:
        """The grant this invite becomes for `user_id`, who signed in with its email."""
        return NewProjectGrant(project_id=self.project_id, user_id=user_id, role=self.role)


class ProjectInvite(NewProjectInvite, frozen=True, extra="forbid"):
    """An invite stored in the database."""

    id: int


class AmbiguousProjectError(LookupError):
    """More than one project the caller can write to has the requested name -- they must pick one by id."""


class ProjectLockedError(Exception):
    """A plugin refuses new runs in a project for now: its message says why, and what ends it."""


class EntityGoneError(ValueError):
    """
    What a write names doesn't exist, or was deleted: nothing logged to it can ever land, so it is not worth a retry.

    A `ValueError`, as the store's refusals of bad input are, for the callers that catch one.
    """


class NotInTrashError(ValueError):
    """A purge of what isn't in the Trash (restored since it was asked for, say): there is nothing to purge."""


class MergeRefusedError(ValueError):
    """
    A merge that can't be done as asked: into itself, across projects, or of an experiment with a run still running.

    A run still running would have its next batch refused, as it names the experiment it started in.
    """
