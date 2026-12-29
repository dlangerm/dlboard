"""
Authorization: the `DataStore`/`ArtifactStore` as one specific user is allowed to use it.

`get_data_store()` hands every request one of these, bound to whoever the request gate
authenticated -- so access control is structural, not a convention every page, callback, and
REST handler (or every storage backend) has to remember. A backend stays a dumb store with no idea
who's asking.

Every `DataStore` method is overridden explicitly -- there's deliberately no `__getattr__`
fallthrough, and `authorization_test.py` fails if a protocol method is ever added without a
decision here about who may call it.

The rules, in short (see `models.ProjectRole`): reading anything in a project needs `VIEWER`,
writing to it needs `EDITOR`, managing its members needs `OWNER`. A single entity the caller can't
see reads as missing (`None`), exactly like one that doesn't exist; a write it isn't allowed raises
`PermissionError` (a 403 over REST). Site-wide `Scope`s still gate what they always did (restore,
purge, the audit log), plus user management.

Under a provider that doesn't verify identity (see `AuthProvider.verifies_identity`) grants
aren't enforced at all -- every caller is an `EDITOR` everywhere, which is exactly the
local single-user experience -- and deletes stay gated by scope alone, as they always were.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NoReturn, Self

from dlboard import models
from dlboard.models import ProjectRole, Scope, has_scope, require_scope
from dlboard.serve._backend._setting_rules import SettingRule, SettingWrite

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence, Set
    from datetime import datetime

    from flask import Response
    from pydantic import AnyUrl
    from werkzeug.datastructures import FileStorage

    from dlboard.serve._backend._metric_frame import MetricFrame, MetricKeySummary
    from dlboard.serve._backend._run_guards import RunGuard
    from dlboard.serve._backend._series_marks import FamilyMark, SeriesKind, SeriesMark


def _forbid(what: str) -> NoReturn:
    msg = f"Not allowed: {what}"
    raise PermissionError(msg)


class AuthorizingDataStore(models.DataStore[[]]):
    """A `DataStore` that only lets `actor` do what their project roles and scopes allow."""

    def __init__(  # noqa: PLR0913 -- what a request's store is built from, each once
        self,
        inner: models.DataStore[...],
        actor: models.User,
        *,
        enforce_grants: bool,
        new_project_access: ProjectRole | None = None,
        setting_rules: Mapping[str, SettingRule] | None = None,
        run_guards: Sequence[RunGuard] = (),
        run_scope: models.RunId | None = None,
    ) -> None:
        self._inner = inner
        self._actor = actor
        self._run_scope = run_scope
        self._enforce = enforce_grants
        self._new_project_access = new_project_access
        self._setting_rules = setting_rules or {}
        self._run_guards = run_guards
        # Loaded lazily, once per request (one of these never outlives the request it was made for).
        self._projects: dict[models.ProjectId, models.Project] | None = None
        self._project_rows: dict[models.ProjectId, models.Project | None] = {}
        self._granted: dict[models.ProjectId, ProjectRole] | None = None
        self._experiment_projects: dict[models.ExperimentId, models.ProjectId | None] = {}
        self._settings: dict[tuple[str, int], models.ScopedSettings] = {}

    @classmethod
    def get_or_create(cls) -> Self:
        """Never built this way -- `get_data_store()` builds one per request, around the real store."""
        msg = f"{cls.__name__} is built per request by get_data_store()"
        raise TypeError(msg)

    @property
    def backend_name(self) -> str:
        """The wrapped store's class name, for display (e.g. the admin page's About tab)."""
        return self._inner.__class__.__name__

    @property
    def actor(self) -> models.User:
        """Who this store is acting as."""
        return self._actor

    # -- Resolving roles ----------------------------------------------------------------------------

    def _all_projects(self) -> dict[models.ProjectId, models.Project]:
        if self._projects is None:
            self._projects = {p.id: p for p in self._inner.get_projects()}
        return self._projects

    def _project(self, project_id: models.ProjectId) -> models.Project | None:
        """
        One (non-deleted) project's row: of every project if this request read them, else read alone, once.

        A role on one project never reads them all: on a server with many projects, every request would.
        """
        if self._projects is not None:
            return self._projects.get(project_id)
        if project_id not in self._project_rows:
            self._project_rows[project_id] = self._inner.get_project(project_id)
        return self._project_rows[project_id]

    def _forget_projects(self) -> None:
        """Drop what this request read of the projects and the actor's grants, after a write that changed them."""
        self._projects, self._granted = None, None
        self._project_rows.clear()
        self._experiment_projects.clear()

    def _granted_roles(self) -> dict[models.ProjectId, ProjectRole]:
        if self._granted is None:
            self._granted = {}
            for grant in self._inner.grants_for(self._actor):
                held = self._granted.get(grant.project_id)
                if held is None or grant.role.includes(held):
                    self._granted[grant.project_id] = grant.role
        return self._granted

    def role_on(self, project_id: models.ProjectId | None) -> ProjectRole | None:
        """The actor's effective role on `project_id`, or `None` if they can't see it at all."""
        if not self._enforce:
            return ProjectRole.EDITOR
        if project_id is None:
            return None
        if has_scope(self._actor, Scope.ALL):
            return ProjectRole.OWNER
        project = self._project(project_id)
        everyone_role = project.everyone_role if project else None
        roles = [r for r in (self._granted_roles().get(project_id), everyone_role) if r]
        return max(roles, key=list(ProjectRole).index, default=None)

    def _can(self, project_id: models.ProjectId | None, role: ProjectRole) -> bool:
        held = self.role_on(project_id)
        return held is not None and held.includes(role)

    def _require(self, project_id: models.ProjectId | None, role: ProjectRole) -> None:
        if not self._can(project_id, role):
            msg = f"User {self._actor.id} needs the {role} role on project {project_id}"
            raise PermissionError(msg)

    def _require_scope_or_role(
        self, scope: Scope, project_id: models.ProjectId | None, role: ProjectRole
    ) -> None:
        """Deletes: the site-wide scope always suffices; a project role only does when grants are enforced."""
        if not (has_scope(self._actor, scope) or (self._enforce and self._can(project_id, role))):
            require_scope(self._actor, scope)

    def _bound(self, actor: models.User) -> models.User:
        """The actor this store is bound to -- refusing a call that claims to act as anyone else."""
        if actor.id != self._actor.id:
            msg = f"User {self._actor.id} cannot act as user {actor.id}"
            raise PermissionError(msg)
        return self._actor

    def _require_self_or(self, user_id: models.UserId | None, scope: Scope) -> None:
        if user_id != self._actor.id:
            require_scope(self._actor, scope)

    def _experiment_project(self, experiment_id: models.ExperimentId) -> models.ProjectId | None:
        if experiment_id not in self._experiment_projects:
            experiment = self._inner.get_experiment(experiment_id)
            self._experiment_projects[experiment_id] = experiment.project_id if experiment else None
        return self._experiment_projects[experiment_id]

    def _page_project(
        self,
        *,
        run_id: models.RunId | None,
        experiment_id: models.ExperimentId | None,
        project_id: models.ProjectId | None,
    ) -> models.ProjectId | None:
        if run_id is not None:
            return self._run_project(run_id)
        if experiment_id is not None:
            return self._experiment_project(experiment_id)
        return project_id

    def _require_in_run_scope(self, run_ids: Iterable[models.RunId]) -> None:
        """
        Raise unless every run of `run_ids` is the one a run token is for: on top of the roles, never instead of them.

        Only the calls a run's client makes ask (the request gate turns a run token away from every other route); with any
        other credential there is no run scope, and this allows everything.
        """
        if self._run_scope is not None and set(run_ids) - {self._run_scope}:
            _forbid(f"a run token logs to run {self._run_scope} alone")

    def require_runs_write(self, runs: Collection[tuple[models.RunId, models.ExperimentId]]) -> None:
        """
        Raise unless the actor may log data to each `(run_id, experiment_id)` of `runs`, each run really of its experiment.

        Every logged batch asks, so it is one read for all of them (`_places`), which names each run's project too.
        """
        self._require_in_run_scope(run_id for run_id, _ in runs)
        if not self._enforce:
            return  # every role is an editor's (`role_on`), and a run that is gone is the store's to refuse
        places = self._places(frozenset(run_id for run_id, _ in runs))
        for run_id, experiment_id in runs:
            place = places.get(run_id)
            if place is None or place.experiment_id != experiment_id:
                msg = f"Run {run_id} does not belong to experiment {experiment_id}"
                raise PermissionError(msg)
            self._require(place.project.id, ProjectRole.EDITOR)

    def _places(self, run_ids: frozenset[models.RunId]) -> dict[models.RunId, models.RunPlace]:
        """Where each run lives (`DataStore.run_places`), its experiment's project and that project's row kept for this request."""
        places = self._inner.run_places(run_ids)
        for place in places.values():
            self._experiment_projects[place.experiment_id] = place.project.id
            self._project_rows[place.project.id] = place.project
        return places

    def _run_project(self, run_id: models.RunId) -> models.ProjectId | None:
        place = self._places(frozenset({run_id})).get(run_id)
        return place.project.id if place else None

    # -- Users and credentials ------------------------------------------------------------------------

    def get_or_create_user(self, principal: models.Principal) -> models.User:
        require_scope(self._actor, Scope.USER_MANAGE)
        return self._inner.get_or_create_user(principal)

    def get_user(self, user_id: models.UserId) -> models.User | None:
        return next(iter(self.get_users([user_id])), None)

    def find_user(self, username: str) -> models.User | None:
        return self._inner.find_user(username)

    def update_user(self, user: models.User) -> models.User:
        """
        Update a user. `Scope.USER_MANAGE` alone is never enough to touch `Scope.ALL`.

        Granting `ALL` to anyone (including yourself) or changing an existing `ALL` admin's record
        at all -- scopes, disabling them, anything -- needs `ALL` itself. Otherwise `USER_MANAGE`
        is a strictly weaker scope than `ALL` in name only: its holder could self-escalate to full
        admin, or lock out a real one, with no `ALL` of their own.
        """
        require_scope(self._actor, Scope.USER_MANAGE)
        existing = self._inner.get_user(user.id)
        touches_all_admin = Scope.ALL in user.scopes or (
            existing is not None and Scope.ALL in existing.scopes
        )
        if touches_all_admin:
            require_scope(self._actor, Scope.ALL)
        return self._inner.update_user(user)

    def get_users(
        self,
        user_ids: Collection[models.UserId] | None = None,
        *,
        name_contains: str = "",
        limit: int | None = None,
    ) -> list[models.User]:
        """Everyone, for an admin; otherwise the actor and the members and creators of the projects they can see."""
        if self._enforce and not has_scope(self._actor, Scope.USER_MANAGE):
            user_ids = self._visible_user_ids(user_ids)
        return self._inner.get_users(user_ids, name_contains=name_contains, limit=limit)

    def _visible_user_ids(self, among: Collection[models.UserId] | None) -> frozenset[models.UserId]:
        """The users the actor may see (of `among`, if given): asked of the database for those, not for every user."""
        visible = frozenset(self._visible_project_ids())
        projects = self._all_projects()
        known: set[models.UserId | None] = {self._actor.id}
        known.update(g.user_id for g in self._inner.list_project_grants(visible, user_ids=among))
        known.update(projects[pid].created_by for pid in visible)
        return frozenset(
            user_id for user_id in known if user_id is not None and (among is None or user_id in among)
        )

    def create_api_token(self, token: models.NewApiToken) -> models.ApiToken:
        """Your own token, never minted with a run token; a run token also expires, and needs the editor role on its run."""
        self._require_self_or(token.user_id, Scope.USER_MANAGE)
        if self._run_scope is not None:
            _forbid("a run token cannot mint tokens")
        if token.run_id is not None:
            if token.expires_at is None:
                _forbid("a run token always expires")
            self._require(self._run_project(token.run_id), ProjectRole.EDITOR)
        return self._inner.create_api_token(token)

    def get_api_token(self, token_id: str) -> models.HeldApiToken | None:  # noqa: ARG002
        _forbid("API tokens are only looked up by the request gate")

    def list_api_tokens(self, user_id: models.UserId) -> list[models.ApiToken]:
        self._require_self_or(user_id, Scope.USER_MANAGE)
        return self._inner.list_api_tokens(user_id)

    def revoke_api_token(self, api_token_id: int, user_id: models.UserId) -> None:
        self._require_self_or(user_id, Scope.USER_MANAGE)
        self._inner.revoke_api_token(api_token_id, user_id)

    def touch_api_token(self, api_token_id: int) -> None:  # noqa: ARG002
        _forbid("API tokens are only touched by the request gate")

    def get_password_credential(self, user_id: models.UserId) -> models.PasswordCredential | None:  # noqa: ARG002
        _forbid("password hashes are only read by the password provider")

    def set_password_credential(self, credential: models.PasswordCredential) -> None:
        self._require_self_or(credential.user_id, Scope.USER_MANAGE)
        self._inner.set_password_credential(credential)

    def add_password_credential(self, credential: models.PasswordCredential) -> bool:
        self._require_self_or(credential.user_id, Scope.USER_MANAGE)
        return self._inner.add_password_credential(credential)

    def set_refresh_credential(self, credential: models.RefreshCredential) -> None:  # noqa: ARG002
        _forbid("refresh tokens are only kept by the OIDC provider's sign-in")

    def delete_refresh_credential(self, user_id: models.UserId) -> None:  # noqa: ARG002
        _forbid("refresh tokens are only forgotten by the OIDC provider")

    def refresh_credentials_due(
        self,
        checked_before: datetime,  # noqa: ARG002
        *,
        limit: int,  # noqa: ARG002
    ) -> list[models.RefreshCredential]:
        _forbid("refresh tokens are only read by the custodian")

    # -- Projects and their grants ----------------------------------------------------------------

    def _visible_project_ids(self) -> Iterator[models.ProjectId]:
        return (pid for pid in self._all_projects() if self._can(pid, ProjectRole.VIEWER))

    def list_project_grants(
        self, project_ids: Collection[models.ProjectId], *, user_ids: Collection[models.UserId] | None = None
    ) -> list[models.ProjectGrant]:
        return self._inner.list_project_grants(
            [p for p in project_ids if self._can(p, ProjectRole.VIEWER)], user_ids=user_ids
        )

    def grants_for(self, user: models.User) -> list[models.ProjectGrant]:
        self._require_self_or(user.id, Scope.USER_MANAGE)
        return self._inner.grants_for(user)

    def set_project_grant(self, grant: models.NewProjectGrant) -> models.ProjectGrant:
        self._require(grant.project_id, ProjectRole.OWNER)
        return self._inner.set_project_grant(grant)

    def delete_project_grant(self, project_id: models.ProjectId, grant_id: int) -> None:
        self._require(project_id, ProjectRole.OWNER)
        self._inner.delete_project_grant(project_id, grant_id)

    def set_project_invite(self, invite: models.NewProjectInvite) -> models.ProjectInvite:
        self._require(invite.project_id, ProjectRole.OWNER)
        return self._inner.set_project_invite(invite.model_copy(update={"invited_by": self._actor.id}))

    def list_project_invites(self, project_ids: Collection[models.ProjectId]) -> list[models.ProjectInvite]:
        # An owner's alone, unlike the grants: an invite is an email address, which a viewer has no need of.
        return self._inner.list_project_invites([p for p in project_ids if self._can(p, ProjectRole.OWNER)])

    def delete_project_invite(self, project_id: models.ProjectId, invite_id: int) -> None:
        self._require(project_id, ProjectRole.OWNER)
        self._inner.delete_project_invite(project_id, invite_id)

    def take_project_invites(self, email: str, now: datetime) -> list[models.ProjectInvite]:  # noqa: ARG002
        _forbid("invites are only taken up as their invitee signs in")

    def _as_new(self, project: models.NewProject) -> models.NewProject:
        """`project` as the actor creates it: by them, at the deployment's default `everyone_role` unless it sets one."""
        everyone = project.everyone_role if project.everyone_role is not None else self._new_project_access
        return project.model_copy(update={"created_by": self._actor.id, "everyone_role": everyone})

    def create_project(
        self, project: models.NewProject, *, owner_id: models.UserId | None = None
    ) -> models.Project:
        """
        Create a project owned by the actor, starting at the deployment's default `everyone_role`.

        Its owner's grant is made with it, in one transaction: a project cut short between the two would be one its
        creator can't see. Owned by the actor, whoever `owner_id` names: a request creates projects for itself.
        """
        del owner_id
        created = self._inner.create_project(self._as_new(project), owner_id=self._actor.id)
        self._forget_projects()
        return created

    def get_or_create_owned_project(
        self, project: models.NewProject, owner_id: models.UserId
    ) -> models.Project:
        """`DataStore.get_or_create_owned_project`, for the actor alone: a request makes projects only for itself."""
        if owner_id != self._actor.id:
            _forbid("a project is only made for the actor making it")
        created = self._inner.get_or_create_owned_project(self._as_new(project), self._actor.id)
        self._forget_projects()
        return created

    def get_or_create_project(
        self,
        name: str,
        description: str = "",
        created_by: models.UserId | None = None,  # noqa: ARG002 -- always created by (and owned by) the actor
    ) -> models.Project:
        """
        The project named `name` the actor can write to, creating one if there's none.

        Scoped to the actor's own writable projects, so two people both logging to "mnist" each
        get their own rather than one being refused the other's. Raises `AmbiguousProjectError` if
        the actor can write to more than one project of that name. One the actor creates is made under a lock on them
        (`get_or_create_owned_project`), so their jobs that start at once with a new name share one.
        """
        writable = (p for p in self.get_projects() if p.name == name and self._can(p.id, ProjectRole.EDITOR))
        # Two is all it takes to know the name is ambiguous, so never look past the second match.
        match next(writable, None), next(writable, None):
            case None, _:
                return self.get_or_create_owned_project(
                    models.NewProject(name=name, description=description), self._actor.id
                )
            case models.Project() as project, None:
                return project
            case _:
                msg = f"You can write to more than one project named {name!r}; refer to one by id instead"
                raise models.AmbiguousProjectError(msg)

    def get_project(self, database_id: models.ProjectId) -> models.Project | None:
        return self._inner.get_project(database_id) if self._can(database_id, ProjectRole.VIEWER) else None

    def get_projects(self) -> Iterator[models.Project]:
        projects = self._all_projects()
        return (projects[pid] for pid in self._visible_project_ids())

    def get_project_stats(self) -> dict[models.ProjectId, models.ProjectStats]:
        stats = self._inner.get_project_stats()
        return {pid: stats[pid] for pid in self._visible_project_ids() if pid in stats}

    def update_project(self, project: models.Project) -> models.Project:
        """Rename/redescribe a project (`EDITOR`); changing who it's shared with needs `OWNER`."""
        self._require(project.id, ProjectRole.EDITOR)
        current = self._project(project.id)
        if current is not None and current.everyone_role != project.everyone_role:
            self._require(project.id, ProjectRole.OWNER)
        return self._inner.update_project(project)

    # -- Experiments, runs, and everything logged to them -------------------------------------------

    def create_experiment(self, experiment: models.NewExperiment) -> models.Experiment:
        self._require(experiment.project_id, ProjectRole.EDITOR)
        return self._inner.create_experiment(experiment)

    def get_or_create_experiment(
        self,
        project_id: models.ProjectId,
        name: str = "default",
        created_by: models.UserId | None = None,
        source: models.ExperimentSource | None = None,
    ) -> models.Experiment:
        self._require(project_id, ProjectRole.EDITOR)
        return self._inner.get_or_create_experiment(project_id, name, created_by, source)

    def get_experiment(self, database_id: int) -> models.Experiment | None:
        experiment = self._inner.get_experiment(database_id)
        return experiment if experiment and self._can(experiment.project_id, ProjectRole.VIEWER) else None

    def get_experiments(self, project_id: models.ProjectId) -> Iterator[models.Experiment]:
        self._require(project_id, ProjectRole.VIEWER)
        return self._inner.get_experiments(project_id)

    def search_experiments(
        self,
        project_id: models.ProjectId,
        *,
        name_contains: str = "",
        limit: int = 24,
        offset: int = 0,
        before: tuple[datetime, int] | None = None,
    ) -> models.ExperimentList:
        self._require(project_id, ProjectRole.VIEWER)
        return self._inner.search_experiments(
            project_id, name_contains=name_contains, limit=limit, offset=offset, before=before
        )

    def search_experiments_in(
        self, project_ids: Collection[models.ProjectId], *, name_contains: str, limit: int
    ) -> list[models.Experiment]:
        """Of the projects asked for, only those the viewer sees are searched."""
        return self._inner.search_experiments_in(
            [p for p in project_ids if self._can(p, ProjectRole.VIEWER)],
            name_contains=name_contains,
            limit=limit,
        )

    def get_experiments_by_id(
        self, experiment_ids: Collection[models.ExperimentId]
    ) -> list[models.Experiment]:
        """Only the experiments of projects the viewer sees."""
        return [
            e
            for e in self._inner.get_experiments_by_id(experiment_ids)
            if self._can(e.project_id, ProjectRole.VIEWER)
        ]

    def get_experiment_stats(
        self, project_id: models.ProjectId, experiment_ids: Collection[models.ExperimentId] | None = None
    ) -> dict[models.ExperimentId, models.ActivityStats]:
        self._require(project_id, ProjectRole.VIEWER)
        return self._inner.get_experiment_stats(project_id, experiment_ids)

    def update_experiment(self, experiment: models.Experiment) -> models.Experiment:
        self._require(self._experiment_project(experiment.id), ProjectRole.EDITOR)
        self._require(experiment.project_id, ProjectRole.EDITOR)
        return self._inner.update_experiment(experiment)

    def create_run(self, run: models.NewRun) -> models.Run:
        project_id = self._experiment_project(run.experiment_id)
        self._require(project_id, ProjectRole.EDITOR)
        if project_id is not None:
            for guard in self._run_guards:
                guard(self._inner, project_id)
        return self._inner.create_run(run)

    def get_run(self, run_id: models.RunId) -> models.Run | None:
        if self._run_scope not in (None, run_id):
            return None  # another run is not a run token's to see: as if it were missing
        run = self._inner.get_run(run_id)
        return (
            run
            if run and self._can(self._experiment_project(run.experiment_id), ProjectRole.VIEWER)
            else None
        )

    def finish_run(self, run_id: models.RunId, status: models.RunStatus, ended_at: datetime) -> models.Run:
        self._require_in_run_scope([run_id])
        self._require(self._run_project(run_id), ProjectRole.EDITOR)
        return self._inner.finish_run(run_id, status, ended_at)

    def get_runs(  # noqa: PLR0913 -- one keyword per filter of a run list
        self,
        experiment_id: models.ExperimentId,
        *,
        limit: int | None = 1000,
        offset: int = 0,
        run_ids: frozenset[models.RunId] | None,
        name_contains: str = "",
        created_before: datetime | None = None,
        oldest_first: bool = False,
        include_kept: bool = True,
        tags: frozenset[str] = frozenset(),
        before: tuple[datetime, int] | None = None,
    ) -> Iterator[models.Run]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.get_runs(
            experiment_id,
            limit=limit,
            offset=offset,
            run_ids=run_ids,
            name_contains=name_contains,
            created_before=created_before,
            oldest_first=oldest_first,
            include_kept=include_kept,
            tags=tags,
            before=before,
        )

    def count_runs(
        self,
        experiment_id: models.ExperimentId,
        *,
        before: tuple[datetime, int] | None = None,
        include_kept: bool = True,
        spare_running_after: datetime | None = None,
        limit: int,
    ) -> int:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.count_runs(
            experiment_id,
            before=before,
            include_kept=include_kept,
            spare_running_after=spare_running_after,
            limit=limit,
        )

    def log_metrics(self, metric: Iterable[models.LoggedMetrics]) -> None:
        metric = list(metric)
        self.require_runs_write({(m.run_id, m.experiment_id) for m in metric})
        self._inner.log_metrics(metric)

    def fetch_metrics(
        self,
        experiment_id: models.ExperimentId,
        *,
        keys: frozenset[str] | None = None,
        run_ids: frozenset[models.RunId] | None,
        reduction: models.MetricReduction = models.MetricReduction.HISTORY,
    ) -> MetricFrame:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.fetch_metrics(experiment_id, keys=keys, run_ids=run_ids, reduction=reduction)

    def fetch_metric_slices(
        self,
        experiment_id: models.ExperimentId,
        slicing: models.MetricSlicing,
        *,
        keys: frozenset[str] | None = None,
        run_ids: frozenset[models.RunId] | None,
    ) -> MetricFrame:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.fetch_metric_slices(experiment_id, slicing, keys=keys, run_ids=run_ids)

    def metric_series(
        self,
        experiment_id: models.ExperimentId,
        *,
        run_id: models.RunId,
        key: str,
        after: tuple[int, int] | None,
        limit: int,
    ) -> list[models.UnderlyingMetricTableEntry]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.metric_series(experiment_id, run_id=run_id, key=key, after=after, limit=limit)

    def summarize_metric_keys(self, experiment_id: models.ExperimentId) -> list[str]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.summarize_metric_keys(experiment_id)

    def summarize_metric_steps(
        self, experiment_id: models.ExperimentId, keys: frozenset[str]
    ) -> list[MetricKeySummary]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.summarize_metric_steps(experiment_id, keys)

    def series_marks(
        self,
        experiment_id: models.ExperimentId,
        kind: SeriesKind,
        keys: frozenset[str],
        *,
        run_ids: frozenset[models.RunId] | None,
    ) -> list[SeriesMark]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.series_marks(experiment_id, kind, keys, run_ids=run_ids)

    def fetch_series_bands(
        self, experiment_id: models.ExperimentId, reads: Sequence[models.SeriesBandRead]
    ) -> list[list[models.SeriesBand]]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.fetch_series_bands(experiment_id, reads)

    def fetch_histograms(
        self,
        experiment_id: models.ExperimentId,
        *,
        runs: Mapping[str, Set[models.RunId]],
        max_steps: int,
    ) -> list[models.UnderlyingHistogramTableEntry]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.fetch_histograms(experiment_id, runs=runs, max_steps=max_steps)

    def summarize_histogram_keys(self, experiment_id: models.ExperimentId) -> list[str]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.summarize_histogram_keys(experiment_id)

    def log_hyperparams(self, hyperparams: models.NewHyperParams) -> models.HyperParams:
        self.require_runs_write({(hyperparams.run_id, hyperparams.experiment_id)})
        return self._inner.log_hyperparams(hyperparams)

    def fetch_hyperparams(
        self, experiment_id: models.ExperimentId, *, run_ids: frozenset[models.RunId] | None
    ) -> Iterator[models.HyperParams]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.fetch_hyperparams(experiment_id, run_ids=run_ids)

    def heartbeat(self, run_id: models.RunId) -> None:
        self._require_in_run_scope([run_id])
        self._require(self._run_project(run_id), ProjectRole.EDITOR)
        self._inner.heartbeat(run_id)

    def mark_lost_runs(self, quiet_since: datetime, *, limit: int) -> int:
        # Which runs went quiet is for the custodian's task, which no user is behind.
        require_scope(self._actor, Scope.ALL)
        return self._inner.mark_lost_runs(quiet_since, limit=limit)

    def record_run_context(self, context: models.NewRunContext) -> models.RunContext:
        self.require_runs_write({(context.run_id, context.experiment_id)})
        return self._inner.record_run_context(context)

    def fetch_run_contexts(
        self, experiment_id: models.ExperimentId, *, run_ids: frozenset[models.RunId]
    ) -> list[models.RunContext]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.fetch_run_contexts(experiment_id, run_ids=run_ids)

    def has_run_contexts(self, experiment_id: models.ExperimentId) -> bool:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.has_run_contexts(experiment_id)

    def log_artifact_refs(self, artifacts: Iterable[models.Artifact]) -> None:
        artifacts = list(artifacts)
        self.require_runs_write({(a.run_id, a.experiment_id) for a in artifacts})
        self._inner.log_artifact_refs(artifacts)

    def artifacts_awaiting_thumbnails(self, *, limit: int) -> list[models.Artifact]:  # noqa: ARG002
        _forbid("thumbnails are made by a background task alone")

    def set_thumbnails(self, has_thumbnail: Mapping[int, bool]) -> None:  # noqa: ARG002
        _forbid("thumbnails are made by a background task alone")

    def count_artifacts_by_ref(self, ref: str) -> int:
        """A count, not row contents -- used to decide *whether* a link is safe, not to read anything."""
        return self._inner.count_artifacts_by_ref(ref)

    def get_artifact(self, artifact_id: int) -> models.Artifact | None:
        artifact = self._inner.get_artifact(artifact_id)
        visible = artifact and self._can(self._experiment_project(artifact.experiment_id), ProjectRole.VIEWER)
        return artifact if visible else None

    def fetch_artifacts(
        self,
        experiment_id: models.ExperimentId,
        *,
        keys: frozenset[str] | None = None,
        key_prefixes: frozenset[str] = frozenset(),
        run_ids: frozenset[models.RunId] | None,
        steps: models.StepRange | frozenset[int] | None = None,
    ) -> Iterator[models.Artifact]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.fetch_artifacts(
            experiment_id, keys=keys, key_prefixes=key_prefixes, run_ids=run_ids, steps=steps
        )

    def artifact_series(
        self,
        experiment_id: models.ExperimentId,
        *,
        run_id: models.RunId,
        key: str,
        after: tuple[int | None, int] | None,
        limit: int,
    ) -> list[models.Artifact]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.artifact_series(experiment_id, run_id=run_id, key=key, after=after, limit=limit)

    def fetch_artifacts_at(
        self, experiment_id: models.ExperimentId, reads: Sequence[models.ArtifactRead]
    ) -> list[list[models.Artifact]]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.fetch_artifacts_at(experiment_id, reads)

    def artifact_steps(
        self,
        experiment_id: models.ExperimentId,
        *,
        keys: frozenset[str],
        run_ids: frozenset[models.RunId] | None,
    ) -> dict[str, dict[models.RunId, list[int]]]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.artifact_steps(experiment_id, keys=keys, run_ids=run_ids)

    def artifact_ends(
        self,
        experiment_id: models.ExperimentId,
        *,
        keys: frozenset[str] = frozenset(),
        key_prefixes: frozenset[str] = frozenset(),
        run_ids: frozenset[models.RunId] | None,
    ) -> dict[tuple[models.RunId, str], models.StepRange]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.artifact_ends(experiment_id, keys=keys, key_prefixes=key_prefixes, run_ids=run_ids)

    def artifact_family_marks(
        self,
        experiment_id: models.ExperimentId,
        key_prefixes: frozenset[str],
        *,
        run_ids: frozenset[models.RunId] | None,
    ) -> dict[str, list[FamilyMark]]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.artifact_family_marks(experiment_id, key_prefixes, run_ids=run_ids)

    def summarize_artifact_keys(self, experiment_id: models.ExperimentId) -> list[models.Artifact]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.summarize_artifact_keys(experiment_id)

    # -- Pages, views, and notes --------------------------------------------------------------------

    def get_or_create_page[Dataframe, Chart](
        self,
        page_type: type[models.Page[Dataframe, Chart]],
        *,
        run_id: models.RunId | None = None,
        experiment_id: models.ExperimentId | None = None,
        project_id: models.ProjectId | None = None,
        new_page_type: type[models.NewPage[Dataframe, Chart]] | None = None,
    ) -> models.Page[Dataframe, Chart]:
        owner = self._page_project(run_id=run_id, experiment_id=experiment_id, project_id=project_id)
        self._require(owner, ProjectRole.VIEWER)
        return self._inner.get_or_create_page(
            page_type,
            run_id=run_id,
            experiment_id=experiment_id,
            project_id=project_id,
            new_page_type=new_page_type,
        )

    def update_page[Dataframe, Chart](
        self, page: models.Page[Dataframe, Chart]
    ) -> models.Page[Dataframe, Chart]:
        """
        Write a page: one's own view freely, the shared page only as an `EDITOR`.

        Nothing about how a page is being browsed (which panel is open, which tab) is stored on it, so
        a `VIEWER` has nothing of the shared page's to change -- not its panels, and not its settings
        (which runs it leaves out, say), which are as much what everyone sees as its panels are.
        """
        project_id = self._page_project(
            run_id=page.run_id, experiment_id=page.experiment_id, project_id=page.project_id
        )
        if page.owner_id is not None:
            stored = self._inner.get_view(type(page), page.id)
            if stored is None or stored.owner_id != self._actor.id or page.owner_id != self._actor.id:
                _forbid("only a view's owner can change it")
            self._require(project_id, ProjectRole.VIEWER)
            return self._inner.update_page(page)
        self._require(project_id, ProjectRole.EDITOR)
        return self._inner.update_page(page)

    def create_view[Dataframe, Chart](
        self, page_type: type[models.Page[Dataframe, Chart]], view: models.NewPage[Dataframe, Chart]
    ) -> models.Page[Dataframe, Chart]:
        if view.owner_id != self._actor.id:
            _forbid("a view can only be saved as its own owner")
        owner = self._page_project(
            run_id=view.run_id, experiment_id=view.experiment_id, project_id=view.project_id
        )
        self._require(owner, ProjectRole.VIEWER)
        return self._inner.create_view(page_type, view)

    def get_view[Dataframe, Chart](
        self, page_type: type[models.Page[Dataframe, Chart]], view_id: models.ViewId
    ) -> models.Page[Dataframe, Chart] | None:
        """A view by id, if `self._actor` can see it: its owner, always; anyone else only if it's shared."""
        view = self._inner.get_view(page_type, view_id)
        if view is None:
            return None
        if self._enforce and view.owner_id != self._actor.id and not view.shared:
            return None
        owner = self._page_project(
            run_id=view.run_id, experiment_id=view.experiment_id, project_id=view.project_id
        )
        return view if self._can(owner, ProjectRole.VIEWER) else None

    def list_views(
        self, experiment_id: models.ExperimentId, viewer_id: models.UserId
    ) -> list[models.ViewSummary]:
        self._require_self_or(viewer_id, Scope.ALL)
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.list_views(experiment_id, viewer_id)

    def delete_view(self, view_id: models.ViewId, owner_id: models.UserId) -> None:
        self._require_self_or(owner_id, Scope.ALL)
        self._inner.delete_view(view_id, owner_id)

    # -- Comparisons ---------------------------------------------------------------------------------
    #
    # A comparison is a view scoped to a project, so it is seen as one is: by its owner, and by anyone who can see
    # the project if it is shared. Its runs are the one thing a shared one lets other people change: any editor of
    # the project may add and remove them, while its charts and settings stay its owner's (an edit forks a copy).

    def _visible_comparison(self, page_id: models.ViewId) -> models.Page[Any, Any]:
        page = self.get_view(models.Page[Any, Any], page_id)
        if page is None or page.project_id is None:
            _forbid("there is no such comparison, or it is not yours to see")
        return page

    def _may_change_runs(
        self, owner_id: models.UserId, project_id: models.ProjectId | None, *, shared: bool
    ) -> bool:
        """The one rule of who changes a comparison's runs: its owner, or an editor of the project if it is shared."""
        return owner_id == self._actor.id or (shared and self._can(project_id, ProjectRole.EDITOR))

    def _editable_comparison(self, page_id: models.ViewId) -> models.Page[Any, Any]:
        page = self._visible_comparison(page_id)
        if page.owner_id is None or not self._may_change_runs(
            page.owner_id, page.project_id, shared=page.shared
        ):
            _forbid("only a comparison's owner, or an editor of a shared one, can change its runs")
        return page

    def create_comparison[Dataframe, Chart](
        self,
        page_type: type[models.Page[Dataframe, Chart]],
        comparison: models.NewPage[Dataframe, Chart],
        run_ids: frozenset[models.RunId],
    ) -> models.Page[Dataframe, Chart]:
        if comparison.owner_id != self._actor.id:
            _forbid("a comparison can only be saved as its own owner")
        self._require(comparison.project_id, ProjectRole.VIEWER)
        return self._inner.create_comparison(page_type, comparison, run_ids)

    def comparison_runs(self, page_id: models.ViewId) -> list[models.Run]:
        self._visible_comparison(page_id)
        return self._inner.comparison_runs(page_id)

    def add_comparison_runs(
        self, page_id: models.ViewId, run_ids: frozenset[models.RunId], *, added_by: models.UserId
    ) -> int:
        if added_by != self._actor.id:
            _forbid("a run can only be added to a comparison as yourself")
        self._editable_comparison(page_id)
        return self._inner.add_comparison_runs(page_id, run_ids, added_by=added_by)

    def remove_comparison_runs(self, page_id: models.ViewId, run_ids: frozenset[models.RunId]) -> None:
        self._editable_comparison(page_id)
        self._inner.remove_comparison_runs(page_id, run_ids)

    def list_comparisons(
        self, project_id: models.ProjectId, viewer_id: models.UserId
    ) -> list[models.ComparisonSummary]:
        self._require_self_or(viewer_id, Scope.ALL)
        self._require(project_id, ProjectRole.VIEWER)
        return self._inner.list_comparisons(project_id, viewer_id)

    def search_comparisons(  # noqa: PLR0913 -- one keyword per filter of a comparison list, and its page
        self,
        project_id: models.ProjectId,
        viewer_id: models.UserId,
        *,
        name_contains: str = "",
        which: models.ComparisonFilter = models.ComparisonFilter.VISIBLE,
        limit: int = 24,
        offset: int = 0,
    ) -> models.ComparisonList:
        self._require_self_or(viewer_id, Scope.ALL)
        self._require(project_id, ProjectRole.VIEWER)
        if which is models.ComparisonFilter.EDITABLE:
            # `_may_change_runs` as a filter the store can page: the viewer sees their own and shared ones, so an editor
            # of the project may change every one of them, and anyone else only their own.
            editor = self._can(project_id, ProjectRole.EDITOR)
            which = models.ComparisonFilter.VISIBLE if editor else models.ComparisonFilter.OWN
        return self._inner.search_comparisons(
            project_id, viewer_id, name_contains=name_contains, which=which, limit=limit, offset=offset
        )

    def search_comparisons_in(
        self,
        project_ids: Collection[models.ProjectId],
        viewer_id: models.UserId,
        *,
        name_contains: str,
        limit: int,
    ) -> list[models.ComparisonSummary]:
        """As `search_comparisons`, of only the projects asked for that the viewer sees."""
        self._require_self_or(viewer_id, Scope.ALL)
        return self._inner.search_comparisons_in(
            [p for p in project_ids if self._can(p, ProjectRole.VIEWER)],
            viewer_id,
            name_contains=name_contains,
            limit=limit,
        )

    def comparison_summary(self, page_id: models.ViewId) -> models.ComparisonSummary | None:
        if self.get_view(models.Page[Any, Any], page_id) is None:
            return None
        return self._inner.comparison_summary(page_id)

    def can_change_comparison_runs(self, page_id: models.ViewId) -> bool:
        page = self.get_view(models.Page[Any, Any], page_id)
        return (
            page is not None
            and page.project_id is not None
            and page.owner_id is not None
            and self._may_change_runs(page.owner_id, page.project_id, shared=page.shared)
        )

    def add_comment(self, comment: models.NewComment) -> models.Comment:
        if comment.author_id != self._actor.id:
            _forbid("a note can only be posted as its own author")
        self._require(self._experiment_project(comment.experiment_id), ProjectRole.VIEWER)
        return self._inner.add_comment(comment)

    def list_comments(self, experiment_id: models.ExperimentId) -> list[models.Comment]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.list_comments(experiment_id)

    def delete_comment(self, comment_id: int, author_id: models.UserId) -> None:
        self._require_self_or(author_id, Scope.ALL)
        self._inner.delete_comment(comment_id, author_id)

    # -- Pins ---------------------------------------------------------------------------------------
    #
    # A pin is attribution, like a note: anyone who can see a run can pin it, as themselves, and
    # everyone in the project sees who did.

    def pin_runs(
        self,
        pinned_by: models.UserId,
        run_ids: frozenset[models.RunId],
        color: models.PinColor = models.PinColor.PLAIN,
    ) -> None:
        if pinned_by != self._actor.id:
            _forbid("a run can only be pinned as yourself")
        self._require_in_run_scope(run_ids)
        # Two reads whatever the number of runs: which experiments they are of, then who may see each (cached).
        experiments = self._inner.run_experiments(run_ids)
        if self._enforce and experiments.keys() != run_ids:
            _forbid("a run that does not exist, or is not yours to see, cannot be pinned")
        for project_id in {self._experiment_project(e) for e in set(experiments.values())}:
            self._require(project_id, ProjectRole.VIEWER)
        self._inner.pin_runs(pinned_by, run_ids, color)

    def unpin_runs(
        self, pinned_by: models.UserId, run_ids: frozenset[models.RunId], color: models.PinColor
    ) -> None:
        self._require_self_or(pinned_by, Scope.ALL)
        self._inner.unpin_runs(pinned_by, run_ids, color)

    def run_experiments(self, run_ids: frozenset[models.RunId]) -> dict[models.RunId, models.ExperimentId]:
        """Only the runs of experiments the actor can see: which experiment a run is of is not for anyone to ask."""
        found = self._inner.run_experiments(run_ids)
        return {
            run_id: experiment_id
            for run_id, experiment_id in found.items()
            if self._can(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        }

    def run_places(self, run_ids: frozenset[models.RunId]) -> dict[models.RunId, models.RunPlace]:
        """Only the runs of projects the actor can see, as `run_experiments`."""
        return {
            run_id: place
            for run_id, place in self._places(run_ids).items()
            if self._can(place.project.id, ProjectRole.VIEWER)
        }

    def pins_of(
        self, experiment_id: models.ExperimentId, *, run_ids: frozenset[models.RunId] | None
    ) -> dict[models.RunId, list[models.NamedPin]]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.pins_of(experiment_id, run_ids=run_ids)

    def pinned_run_ids(  # noqa: PLR0913 -- the filters of `list_pinned_runs`, and how many runs
        self,
        project_id: models.ProjectId,
        *,
        colors: frozenset[models.PinColor] | None = None,
        pinned_by: frozenset[models.UserId] | None = None,
        experiment_id: models.ExperimentId | None = None,
        name_contains: str = "",
        limit: int,
    ) -> list[models.RunId]:
        self._require(project_id, ProjectRole.VIEWER)
        return self._inner.pinned_run_ids(
            project_id,
            colors=colors,
            pinned_by=pinned_by,
            experiment_id=experiment_id,
            name_contains=name_contains,
            limit=limit,
        )

    def list_pinners(self, project_id: models.ProjectId) -> list[models.Pinner]:
        self._require(project_id, ProjectRole.VIEWER)
        return self._inner.list_pinners(project_id)

    def list_pinned_runs(  # noqa: PLR0913 -- one keyword per filter of the pinned-runs list
        self,
        project_id: models.ProjectId,
        *,
        colors: frozenset[models.PinColor] | None = None,
        pinned_by: frozenset[models.UserId] | None = None,
        experiment_id: models.ExperimentId | None = None,
        name_contains: str = "",
        limit: int = 25,
        offset: int = 0,
    ) -> models.PinnedRuns:
        self._require(project_id, ProjectRole.VIEWER)
        return self._inner.list_pinned_runs(
            project_id,
            colors=colors,
            pinned_by=pinned_by,
            experiment_id=experiment_id,
            name_contains=name_contains,
            limit=limit,
            offset=offset,
        )

    def pin_counts(self, project_id: models.ProjectId) -> dict[models.PinColor, int]:
        self._require(project_id, ProjectRole.VIEWER)
        return self._inner.pin_counts(project_id)

    # -- Kept runs, retention -----------------------------------------------------------------------
    #
    # Keeping a run takes it out of retention's reach, so it is an editor's call; letting it go again, or deleting it,
    # is an owner's, or else an editor could undo what keeping is for. An admin (`Scope.ALL`) is an owner everywhere,
    # also where grants are not enforced, as a local deployment's one user is.

    def _require_owner(self, project_id: models.ProjectId | None) -> None:
        self._require_scope_or_role(Scope.ALL, project_id, ProjectRole.OWNER)

    def _run_projects(
        self, experiments: Mapping[models.RunId, models.ExperimentId]
    ) -> dict[models.ProjectId, set[models.RunId]]:
        """The project of each run (by the experiment each is of) that exists, with which of them are of it."""
        by_project: dict[models.ProjectId, set[models.RunId]] = {}
        for run_id, experiment_id in experiments.items():
            project_id = self._experiment_project(experiment_id)
            if project_id is not None:
                by_project.setdefault(project_id, set()).add(run_id)
        return by_project

    def _kept_among(self, experiments: Mapping[models.RunId, models.ExperimentId]) -> frozenset[models.RunId]:
        """Which of the runs (by the experiment each is of) are kept, an experiment at a time."""
        by_experiment: dict[models.ExperimentId, set[models.RunId]] = {}
        for run_id, experiment_id in experiments.items():
            by_experiment.setdefault(experiment_id, set()).add(run_id)
        return frozenset().union(
            *(self._inner.kept_runs(e, run_ids=frozenset(runs)) for e, runs in by_experiment.items())
        )

    def keep_runs(self, run_ids: frozenset[models.RunId], actor: models.User) -> None:
        self._require_in_run_scope(run_ids)
        by_project = self._run_projects(self._inner.run_experiments(run_ids))
        if self._enforce and set().union(*by_project.values()) != run_ids:
            _forbid("a run that does not exist, or is not yours to see, cannot be kept")
        for project_id in by_project:
            self._require(project_id, ProjectRole.EDITOR)
        self._inner.keep_runs(run_ids, self._bound(actor))

    def tag_runs(self, run_ids: frozenset[models.RunId], names: frozenset[str], actor: models.User) -> None:
        self._require_in_run_scope(run_ids)
        by_project = self._run_projects(self._inner.run_experiments(run_ids))
        if self._enforce and set().union(*by_project.values()) != run_ids:
            _forbid("a run that does not exist, or is not yours to see, cannot be tagged")
        for project_id in by_project:
            self._require(project_id, ProjectRole.EDITOR)
        self._inner.tag_runs(run_ids, names, self._bound(actor))

    def untag_runs(self, run_ids: frozenset[models.RunId], names: frozenset[str]) -> None:
        self._require_in_run_scope(run_ids)
        for project_id in self._run_projects(self._inner.run_experiments(run_ids)) or {None}:
            self._require(project_id, ProjectRole.EDITOR)
        self._inner.untag_runs(run_ids, names)

    def run_tags(self, run_ids: frozenset[models.RunId]) -> dict[models.RunId, list[str]]:
        self._require_in_run_scope(run_ids)
        for project_id in self._run_projects(self._inner.run_experiments(run_ids)):
            self._require(project_id, ProjectRole.VIEWER)
        return self._inner.run_tags(run_ids)

    def search_tags(self, project_id: models.ProjectId, *, search: str = "", limit: int) -> list[str]:
        self._require(project_id, ProjectRole.VIEWER)
        return self._inner.search_tags(project_id, search=search, limit=limit)

    def release_runs(self, run_ids: frozenset[models.RunId], actor: models.User) -> None:
        for project_id in self._run_projects(self._inner.run_experiments(run_ids)) or {None}:
            self._require_owner(project_id)
        self._inner.release_runs(run_ids, self._bound(actor))

    def kept_runs(
        self, experiment_id: models.ExperimentId, *, run_ids: frozenset[models.RunId] | None
    ) -> frozenset[models.RunId]:
        self._require(self._experiment_project(experiment_id), ProjectRole.VIEWER)
        return self._inner.kept_runs(experiment_id, run_ids=run_ids)

    # -- Plugins' scoped settings ---------------------------------------------------------------------
    #
    # Each key's rule is its plugin's (`register_setting`): a key with none is the system's alone.

    def _setting_rule(self, key: str) -> SettingRule:
        rule = self._setting_rules.get(key)
        if rule is None:
            _forbid(f"the setting {key!r}, which no plugin lets a request use")
        return rule

    def _require_role_or_admin(self, project_id: models.ProjectId | None, role: ProjectRole) -> None:
        """An owner's role takes an admin's scope where grants are not enforced, as everything an owner does there does."""
        if role is ProjectRole.OWNER:
            self._require_owner(project_id)
        else:
            self._require(project_id, role)

    def _read_settings(self, key: str, project_id: models.ProjectId) -> models.ScopedSettings:
        """A project's settings under `key`, read once per request: the header and a section of a page share one read."""
        if (key, project_id) not in self._settings:
            self._settings[key, project_id] = self._inner.get_scoped_settings(key, project_id)
        return self._settings[key, project_id]

    def get_scoped_settings(self, key: str, project_id: models.ProjectId) -> models.ScopedSettings:
        # As a write: a setting only its owners read (one with a secret in it) is an admin's to read where grants are
        # not enforced, where everyone else is an editor.
        self._require_role_or_admin(project_id, self._setting_rule(key).read)
        return self._read_settings(key, project_id)

    def all_scoped_settings(self, key: str) -> dict[models.ProjectId, models.ScopedSettings]:
        rule = self._setting_rule(key)

        def readable(project_id: models.ProjectId) -> bool:
            try:
                self._require_role_or_admin(project_id, rule.read)
            except PermissionError:
                return False
            return True

        return {
            project_id: found
            for project_id, found in self._inner.all_scoped_settings(key).items()
            if readable(project_id)
        }

    def put_scoped_setting(  # noqa: PLR0913 -- the scope, the value, who writes it, and what it replaces
        self,
        key: str,
        project_id: models.ProjectId,
        experiment_id: models.ExperimentId | None,
        value: dict[str, Any] | None,
        actor: models.User,
        *,
        expected: models.ScopedSetting | models.Overwrite | None = models.Overwrite.ANYTHING,
    ) -> models.ScopedSetting | None:
        rule = self._setting_rule(key)
        self._require_role_or_admin(
            project_id, rule.write_project if experiment_id is None else rule.write_experiment
        )
        if rule.check is not None:
            stored = self._read_settings(key, project_id)
            current = stored.project if experiment_id is None else stored.experiments.get(experiment_id)
            value = rule.check(
                SettingWrite(
                    project_id,
                    experiment_id,
                    value,
                    stored=current.value if current is not None else None,
                    admin=has_scope(self._actor, Scope.ALL),
                    actor_id=self._actor.id,
                )
            )
        self._settings.pop((key, project_id), None)  # what this request reads next is what it wrote
        return self._inner.put_scoped_setting(
            key, project_id, experiment_id, value, self._bound(actor), expected=expected
        )

    def scoped_setting_keys(self) -> dict[str, int]:
        """Keys and counts, never values: an admin's, as what is in the Trash is."""
        require_scope(self._actor, Scope.RESTORE)
        return self._inner.scoped_setting_keys()

    def drop_scoped_settings(self, key: str) -> int:
        """A purge's to delete, and only a key no installed plugin has a rule for: one that has is that plugin's to change."""
        require_scope(self._actor, Scope.PURGE)
        if key in self._setting_rules:
            _forbid(f"deleting the setting {key!r}, which an installed plugin uses")
        return self._inner.drop_scoped_settings(key)

    # -- Soft-delete, restore, purge ------------------------------------------------------------------
    #
    # The `actor` every one of these takes must be the one this store is bound to (see `_bound`) --
    # a caller can't act as anyone but who the request gate authenticated.

    def _artifact_project(self, artifact_id: int) -> models.ProjectId | None:
        artifact = self._inner.get_artifact(artifact_id)
        return self._experiment_project(artifact.experiment_id) if artifact else None

    def delete_project(self, project_id: models.ProjectId, actor: models.User) -> None:
        self._require_scope_or_role(Scope.PROJECT_DELETE, project_id, ProjectRole.OWNER)
        self._inner.delete_project(project_id, self._bound(actor))

    def restore_project(self, project_id: models.ProjectId, actor: models.User) -> None:
        require_scope(self._actor, Scope.RESTORE)
        self._inner.restore_project(project_id, self._bound(actor))

    def purge_project(
        self, project_id: models.ProjectId, actor: models.User, *, pace: models.Pace | None = None
    ) -> None:
        require_scope(self._actor, Scope.PURGE)
        self._inner.purge_project(project_id, self._bound(actor), pace=pace)

    def delete_experiment(self, experiment_id: models.ExperimentId, actor: models.User) -> None:
        """An experiment that holds a kept run is an owner's to delete, as the kept run is."""
        project_id = self._experiment_project(experiment_id)
        self._require_scope_or_role(Scope.EXPERIMENT_DELETE, project_id, ProjectRole.EDITOR)
        if self._inner.kept_runs(experiment_id, run_ids=None):
            self._require_owner(project_id)
        self._inner.delete_experiment(experiment_id, self._bound(actor))

    def restore_experiment(self, experiment_id: models.ExperimentId, actor: models.User) -> None:
        require_scope(self._actor, Scope.RESTORE)
        self._inner.restore_experiment(experiment_id, self._bound(actor))

    def purge_experiment(
        self, experiment_id: models.ExperimentId, actor: models.User, *, pace: models.Pace | None = None
    ) -> None:
        require_scope(self._actor, Scope.PURGE)
        self._inner.purge_experiment(experiment_id, self._bound(actor), pace=pace)

    def merge_projects(
        self, source_id: models.ProjectId, target_id: models.ProjectId, actor: models.User
    ) -> None:
        """An owner's of both: the source goes, and its members are given roles on the target."""
        for project_id in (source_id, target_id):
            self._require_owner(project_id)
        self._inner.merge_projects(source_id, target_id, self._bound(actor))
        self._forget_projects()

    def merge_experiments(
        self, source_id: models.ExperimentId, target_id: models.ExperimentId, actor: models.User
    ) -> None:
        """Whoever may delete the source, as it goes; no run is deleted, so a kept one needs no owner."""
        for experiment_id in (source_id, target_id):
            self._require_scope_or_role(
                Scope.EXPERIMENT_DELETE, self._experiment_project(experiment_id), ProjectRole.EDITOR
            )
        self._inner.merge_experiments(source_id, target_id, self._bound(actor))
        self._forget_projects()

    def delete_run(self, run_id: models.RunId, actor: models.User) -> None:
        """A kept run is an owner's to delete."""
        project_id = self._run_project(run_id)
        self._require_scope_or_role(Scope.RUN_DELETE, project_id, ProjectRole.EDITOR)
        if self._kept_among(self._inner.run_experiments(frozenset({run_id}))):
            self._require_owner(project_id)
        self._inner.delete_run(run_id, self._bound(actor))

    def delete_runs(
        self, run_ids: frozenset[models.RunId], actor: models.User, *, spare_kept: bool = False
    ) -> frozenset[models.RunId]:
        # Which experiment each is of in one read, then their projects, then who may delete in each, and an owner where
        # any is kept (unless kept runs are spared: they are not deleted); a run that is not there is for the store to
        # refuse.
        experiments = self._inner.run_experiments(run_ids)
        kept = frozenset() if spare_kept else self._kept_among(experiments)
        by_project: dict[models.ProjectId | None, set[models.RunId]] = {
            **self._run_projects(experiments)
        } or {None: set()}
        for project_id, runs in by_project.items():
            self._require_scope_or_role(Scope.RUN_DELETE, project_id, ProjectRole.EDITOR)
            if runs & kept:
                self._require_owner(project_id)
        return self._inner.delete_runs(run_ids, self._bound(actor), spare_kept=spare_kept)

    def restore_run(self, run_id: models.RunId, actor: models.User) -> None:
        require_scope(self._actor, Scope.RESTORE)
        self._inner.restore_run(run_id, self._bound(actor))

    def purge_run(self, run_id: models.RunId, actor: models.User, *, pace: models.Pace | None = None) -> None:
        require_scope(self._actor, Scope.PURGE)
        self._inner.purge_run(run_id, self._bound(actor), pace=pace)

    def delete_artifact(self, artifact_id: int, actor: models.User) -> None:
        self._require_scope_or_role(
            Scope.ARTIFACT_DELETE, self._artifact_project(artifact_id), ProjectRole.EDITOR
        )
        self._inner.delete_artifact(artifact_id, self._bound(actor))

    def restore_artifact(self, artifact_id: int, actor: models.User) -> None:
        require_scope(self._actor, Scope.RESTORE)
        self._inner.restore_artifact(artifact_id, self._bound(actor))

    def purge_artifact(self, artifact_id: int, actor: models.User) -> None:
        require_scope(self._actor, Scope.PURGE)
        self._inner.purge_artifact(artifact_id, self._bound(actor))

    # The trash spans every project, so under enforced grants it's an admin-only view.

    def _require_trash_access(self) -> None:
        if self._enforce:
            require_scope(self._actor, Scope.RESTORE)

    def list_deleted_projects(self, limit: int = 100, offset: int = 0) -> Iterator[models.Project]:
        self._require_trash_access()
        return self._inner.list_deleted_projects(limit, offset)

    def list_deleted_experiments(self, limit: int = 100, offset: int = 0) -> Iterator[models.Experiment]:
        self._require_trash_access()
        return self._inner.list_deleted_experiments(limit, offset)

    def list_deleted_runs(self, limit: int = 100, offset: int = 0) -> Iterator[models.Run]:
        self._require_trash_access()
        return self._inner.list_deleted_runs(limit, offset)

    def list_deleted_artifacts(self, limit: int = 100, offset: int = 0) -> Iterator[models.Artifact]:
        self._require_trash_access()
        return self._inner.list_deleted_artifacts(limit, offset)

    def list_audit_log(
        self, actor: models.User, limit: int = 100, offset: int = 0
    ) -> Iterator[models.AuditLogEntry]:
        require_scope(self._actor, Scope.AUDIT_LOG_READ)
        return self._inner.list_audit_log(self._bound(actor), limit=limit, offset=offset)

    def trashed_before(self, entity_type: models.EntityType, cutoff: datetime, *, limit: int) -> list[int]:
        # What the Trash has held longest is for the task that empties it, which no user is behind.
        require_scope(self._actor, Scope.PURGE)
        return self._inner.trashed_before(entity_type, cutoff, limit=limit)


class AuthorizingArtifactStore(models.ArtifactStore[[]]):
    """An `ArtifactStore` that only accepts artifacts for runs its `authorizer`'s actor may write to."""

    def __init__(self, inner: models.ArtifactStore[...], authorizer: AuthorizingDataStore) -> None:
        self._inner = inner
        self._authorizer = authorizer

    @classmethod
    def get_or_create(cls) -> Self:
        """Never built this way -- `get_artifact_store()` builds one per request, around the real store."""
        msg = f"{cls.__name__} is built per request by get_artifact_store()"
        raise TypeError(msg)

    def log_artifacts(self, artifacts: Iterable[tuple[models.NewArtifact, FileStorage]]) -> None:
        artifacts = list(artifacts)
        self._authorizer.require_runs_write({(a.run_id, a.experiment_id) for a, _ in artifacts})
        self._inner.log_artifacts(artifacts)

    def link_artifacts(self, links: Iterable[tuple[models.NewArtifact, AnyUrl]]) -> list[models.Artifact]:
        """
        Register a batch of already-stored artifacts by ref, with no bytes moved.

        Refusing a ref already attached to an existing artifact (regardless of who can see it) is
        what keeps this from being a way to read -- or, on purge, silently orphan -- someone else's
        blob: knowing (or guessing) another project's ref would otherwise be enough to link it into
        a run you do control, and then read it back through your own, now-authorized, artifact id.
        """
        links = list(links)
        self._authorizer.require_runs_write({(a.run_id, a.experiment_id) for a, _ in links})
        already_linked = [ref for _, ref in links if self._authorizer.count_artifacts_by_ref(str(ref)) > 0]
        if already_linked:
            msg = f"refusing to link {len(already_linked)} ref(s) already attached to another artifact: {already_linked}"
            raise models.UnservableArtifactRefError(msg)
        return self._inner.link_artifacts(links)

    def download_artifact(
        self, ref: AnyUrl, size: models.ArtifactSize = models.ArtifactSize.ORIGINAL
    ) -> Response:
        """Only ever reached with a ref read through an authorized `get_artifact` (see `_artifact_download`)."""
        return self._inner.download_artifact(ref, size)

    def read_artifact(self, ref: AnyUrl, *, limit: int) -> bytes | None:
        """Only ever reached with a ref read through an authorized `fetch_artifacts` (the diff chart's pages)."""
        return self._inner.read_artifact(ref, limit=limit)

    def delete_artifact(self, ref: AnyUrl) -> None:
        require_scope(self._authorizer.actor, Scope.PURGE)
        self._inner.delete_artifact(ref)
