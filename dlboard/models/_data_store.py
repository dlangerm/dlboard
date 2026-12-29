"""Defines the protocol for interacting with an arbitrary data store."""

from __future__ import annotations

import dataclasses
import typing
from collections.abc import Callable
from contextlib import AbstractContextManager

from dlboard.models._artifact import ArtifactSize
from dlboard.models._comparison import ComparisonFilter
from dlboard.models._metric import MetricReduction, MetricSlicing, SeriesBand
from dlboard.models._pin import PinColor
from dlboard.models._scoped_setting import Overwrite

SUMMARY_RUNS: typing.Final = 100
"""
How many of an experiment's newest runs a summary judges by: the key summaries and the column catalog read no more than
these, so what they cost does not grow with how many runs an experiment has.
"""


@dataclasses.dataclass(frozen=True)
class StepRange:
    """The steps from `first` to `last`, both included."""

    first: int
    last: int


# Pre-3.12 `TypeVar`/`ParamSpec` style (the client's floor is 3.10) -- `P` is `get_or_create`'s
# constructor signature; `Dataframe`/`Chart` are `Page`'s own two type parameters,
# reused here rather than declared fresh per method (PEP 695's per-method `def foo[T](...)` needs
# 3.12).
_P = typing.ParamSpec("_P")
_Dataframe = typing.TypeVar("_Dataframe")
_Chart = typing.TypeVar("_Chart")

if typing.TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence, Set
    from datetime import datetime

    from flask import Response
    from pydantic import AnyUrl
    from typing_extensions import Self
    from werkzeug.datastructures import FileStorage

    from dlboard import models
    from dlboard.models._ids import ExperimentId, ProjectId, RunId, UserId, ViewId
    from dlboard.serve._backend._metric_frame import MetricFrame, MetricKeySummary
    from dlboard.serve._backend._series_marks import FamilyMark, SeriesKind, SeriesMark


Pace: typing.TypeAlias = Callable[[], AbstractContextManager[None]]
"""
How a purge rests between its chunks: entered around each chunk of work, it waits long enough afterwards to keep the work to
its share of the database (`TaskContext.batch`), or raises to stop it. Without one, a purge goes on without a pause.
"""


class DataStore(typing.Protocol[_P]):
    """Any data store."""

    @classmethod
    def get_or_create(cls, *args: _P.args, **kwargs: _P.kwargs) -> Self:
        """Initialize a data store."""
        ...

    def get_or_create_user(self, principal: models.Principal) -> models.User:
        """
        The user for `principal`'s `(issuer, subject)`, creating it the first time it's seen.

        Refreshes a known user's `email`/`groups` from `principal`. Brand new users are granted no
        scopes -- except the very first `UNVERIFIED_ISSUER` user a store ever creates, which gets
        `Scope.ALL` so a local single-user install has a working admin with zero configuration.
        Raises `UsernameTakenError` if `principal.username` is already taken by a different identity.
        """
        ...

    def get_user(self, user_id: UserId) -> models.User | None:
        """A user by id."""
        ...

    def find_user(self, username: str) -> models.User | None:
        """A user by their (unique) username."""
        ...

    def update_user(self, user: models.User) -> models.User:
        """Update a user, e.g. to grant/revoke scopes or disable them. For admin-driven user management."""
        ...

    def list_project_grants(
        self, project_ids: Collection[ProjectId], *, user_ids: Collection[UserId] | None = None
    ) -> list[models.ProjectGrant]:
        """Every grant on any of `project_ids` (only those naming one of `user_ids`, if given)."""
        ...

    def grants_for(self, user: models.User) -> list[models.ProjectGrant]:
        """Every grant naming `user` directly, or one of `user.groups`."""
        ...

    def set_project_grant(self, grant: models.NewProjectGrant) -> models.ProjectGrant:
        """Grant a role on a project, replacing whatever role that same user/group already had there."""
        ...

    def delete_project_grant(self, project_id: ProjectId, grant_id: int) -> None:
        """Remove one of `project_id`'s grants."""
        ...

    def set_project_invite(self, invite: models.NewProjectInvite) -> models.ProjectInvite:
        """Invite an email to a project: replaces the project's earlier invite of the same address."""
        ...

    def list_project_invites(self, project_ids: Collection[ProjectId]) -> list[models.ProjectInvite]:
        """The invites still waiting on `project_ids`, expired ones included."""
        ...

    def delete_project_invite(self, project_id: ProjectId, invite_id: int) -> None:
        """Withdraw one of `project_id`'s invites."""
        ...

    def take_project_invites(self, email: str, now: datetime) -> list[models.ProjectInvite]:
        """
        Every invite to `email` (any case) that hasn't expired by `now`, for whoever just signed in with it verified.

        Each is gone after, expired ones too: one person's sign-in uses them all up, so none can pass to another.
        """
        ...

    def create_api_token(self, token: models.NewApiToken) -> models.ApiToken:
        """Store a freshly minted API token (its hash -- see `NewApiToken.secret_hash`)."""
        ...

    def get_api_token(self, token_id: str) -> models.HeldApiToken | None:
        """An API token by its public `token_id`, revoked or not, with its user (disabled or not): one read."""
        ...

    def list_api_tokens(self, user_id: UserId) -> list[models.ApiToken]:
        """`user_id`'s API tokens, newest first, including revoked ones."""
        ...

    def revoke_api_token(self, api_token_id: int, user_id: UserId) -> None:
        """Revoke one of `user_id`'s API tokens; anyone else's is left alone."""
        ...

    def touch_api_token(self, api_token_id: int) -> None:
        """Record that an API token was just used."""
        ...

    def get_password_credential(self, user_id: UserId) -> models.PasswordCredential | None:
        """`user_id`'s password hash, if they have one."""
        ...

    def set_password_credential(self, credential: models.PasswordCredential) -> None:
        """Set (or replace) a user's password hash."""
        ...

    def add_password_credential(self, credential: models.PasswordCredential) -> bool:
        """
        Give a user a password hash only if they have none: whether this did.

        Of two at once, one gets it and the other is told so: an account being created is never handed a second password.
        """
        ...

    def set_refresh_credential(self, credential: models.RefreshCredential) -> None:
        """Set (or replace) a user's encrypted refresh token."""
        ...

    def delete_refresh_credential(self, user_id: UserId) -> None:
        """Forget a user's refresh token, if they have one."""
        ...

    def refresh_credentials_due(
        self, checked_before: datetime, *, limit: int
    ) -> list[models.RefreshCredential]:
        """Up to `limit` refresh tokens last renewed before `checked_before`, the longest unchecked first."""
        ...

    def create_project(self, project: models.NewProject, *, owner_id: UserId | None = None) -> models.Project:
        """Create a project, and with it (in the same transaction) an `OWNER` grant to `owner_id`, if given."""
        ...

    def get_or_create_owned_project(self, project: models.NewProject, owner_id: UserId) -> models.Project:
        """
        The live project named `project.name` that `owner_id` created, else `project`, created now and owned by them.

        One at a time per owner: the processes of one person that start at once with a new project name get one project,
        not one each.
        """
        ...

    def get_or_create_project(
        self, name: str, description: str = "", created_by: UserId | None = None
    ) -> models.Project:
        """Get the project named `name`, creating it (with `description`) if it doesn't exist yet."""
        ...

    def get_project(self, database_id: models.ProjectId) -> models.Project | None:
        """A (non-deleted) project by id."""
        ...

    def get_projects(self) -> typing.Iterator[models.Project]:
        """Get all projects."""
        ...

    def get_project_stats(self) -> dict[ProjectId, models.ProjectStats]:
        """Every (non-deleted) project's activity, keyed by project id -- in one read, for a listing."""
        ...

    def update_project(self, project: models.Project) -> models.Project:
        """Update a project."""
        ...

    def create_experiment(self, experiment: models.NewExperiment) -> models.Experiment:
        """Create an experiment within a project."""
        ...

    def get_or_create_experiment(
        self,
        project_id: ProjectId,
        name: str = "default",
        created_by: UserId | None = None,
        source: models.ExperimentSource | None = None,
    ) -> models.Experiment:
        """
        Get the named experiment within a project, creating it if it doesn't exist yet.

        `source` only applies the first time `name` is seen within `project_id` -- once the
        experiment exists, later calls just reuse it as-is.
        """
        ...

    def get_experiment(self, database_id: int) -> models.Experiment | None:
        """Get an experiment by id."""
        ...

    def get_experiments(self, project_id: ProjectId) -> typing.Iterator[models.Experiment]:
        """Get all experiments for a project."""
        ...

    def search_experiments(
        self,
        project_id: ProjectId,
        *,
        name_contains: str = "",
        limit: int = 24,
        offset: int = 0,
        before: tuple[datetime, int] | None = None,
    ) -> models.ExperimentList:
        """
        A page of a project's (non-deleted) experiments, the newest first, and how many matched in all.

        An experiment matches if its name has `name_contains` in it, whatever its case, or it is its id. The page starts
        `offset` in, or after `before` (the `(created_at, id)` of the last experiment of the page before), which is
        sought from rather than counted to: a reader paging through every experiment asks for that.
        """
        ...

    def search_experiments_in(
        self, project_ids: Collection[ProjectId], *, name_contains: str, limit: int
    ) -> list[models.Experiment]:
        """
        The newest `limit` (non-deleted) experiments of any of `project_ids` that match, as `search_experiments`'s do.

        One read over every project asked for, for a search of all of them as someone types (the Ctrl+K palette).
        """
        ...

    def get_experiments_by_id(self, experiment_ids: Collection[ExperimentId]) -> list[models.Experiment]:
        """The (non-deleted) experiments of `experiment_ids` that exist, in no particular order: a read of just those."""
        ...

    def get_experiment_stats(
        self, project_id: ProjectId, experiment_ids: Collection[ExperimentId] | None = None
    ) -> dict[ExperimentId, models.ActivityStats]:
        """
        Each of a project's (non-deleted) experiments' activity, keyed by experiment id -- in one read.

        Only those of `experiment_ids`, if given: a page of them reads only theirs.
        """
        ...

    def update_experiment(self, experiment: models.Experiment) -> models.Experiment:
        """Update an experiment."""
        ...

    def create_run(self, run: models.NewRun) -> models.Run:
        """Create a new run for an experiment."""
        ...

    def get_run(self, run_id: RunId) -> models.Run | None:
        """A (non-deleted) run by id."""
        ...

    def finish_run(self, run_id: RunId, status: models.RunStatus, ended_at: datetime) -> models.Run:
        """
        Record that a run is done: its `status` and when it `ended_at`. Raises if it is missing or deleted.

        Safe to call again (a later stage reporting done): the newest report wins.
        """
        ...

    def get_runs(  # noqa: PLR0913 -- one keyword per filter of a run list
        self,
        experiment_id: ExperimentId,
        *,
        limit: int | None = 1000,
        offset: int = 0,
        run_ids: frozenset[RunId] | None,
        name_contains: str = "",
        created_before: datetime | None = None,
        oldest_first: bool = False,
        include_kept: bool = True,
        tags: frozenset[str] = frozenset(),
        before: tuple[datetime, int] | None = None,
    ) -> typing.Iterator[models.Run]:
        """
        A page of an experiment's (non-deleted) runs, most recently created first (or `oldest_first`).

        A `limit` of `None` is every run, and `run_ids` limits it to those, as it does every read of what runs logged:
        `None` is all of the experiment's, an empty set none. `name_contains` keeps the runs whose name has it in it,
        whatever its case, or whose id it is: what a picker of runs searches by. `created_before` keeps the runs older
        than it, and `include_kept` of `False` leaves the kept runs out: what a retention rule reads. `tags` keeps the runs
        with any of those tags (`tag_runs`). `before` is a `(created_at, id)` of the newest-first order: the page after
        the run it names, sought from it, so a page deep into the list costs what the first does.
        """
        ...

    def count_runs(
        self,
        experiment_id: ExperimentId,
        *,
        before: tuple[datetime, int] | None = None,
        include_kept: bool = True,
        spare_running_after: datetime | None = None,
        limit: int,
    ) -> int:
        """
        How many of an experiment's (non-deleted) runs match, up to `limit`: counted by the database, none of them read.

        `before` is a `(created_at, id)`, in the order `get_runs` lists: only the runs before it. `include_kept` of `False`
        leaves out the kept ones, and `spare_running_after` a run still running that was created after it.
        """
        ...

    def log_metrics(self, metric: Iterable[models.LoggedMetrics]) -> None:
        """Log metrics to the data store."""
        ...

    def fetch_metrics(
        self,
        experiment_id: ExperimentId,
        *,
        keys: frozenset[str] | None = None,
        run_ids: frozenset[RunId] | None,
        reduction: MetricReduction = MetricReduction.HISTORY,
    ) -> MetricFrame:
        """
        An experiment's (non-deleted runs') metrics -- only `keys`, if given, else every metric.

        Every step, unless a `reduction` asks for less (`MetricReduction`): then a row per run and key, found without
        reading the rest, so what it costs does not grow with how long the runs trained.

        A `reduction` is a hint, not a contract: a store may always return every step instead, and the reader
        reduces it itself (a chart's own reduction of the rows it is handed gives the same answer). So a store that
        cannot reduce cheaply need not, and a `MetricReduction` added later does not break one that predates it.
        """

    def fetch_metric_slices(
        self,
        experiment_id: ExperimentId,
        slicing: MetricSlicing,
        *,
        keys: frozenset[str] | None = None,
        run_ids: frozenset[RunId] | None,
    ) -> MetricFrame:
        """
        An experiment's (non-deleted runs') metrics as `MetricReduction.SLICED`: only `keys`, if given.

        A series of at most `2 * slicing.slices` values is every one of them. A longer one is two rows for
        each slice of its steps: the lowest value (`slice_low_column`) at the slice's first step, and at its
        last the highest, under the metric's own name, with the averages asked for (`slice_average_column`).
        The slices are the same for every run of a metric, so lines drawn from them meet, and start at a
        multiple of their width, a power of two, so they stay put as a run trains. A step logged twice counts
        as its newest write.

        Of the runs of a metric that logged more than can be read of it, the newest are read, each whole. Each
        other has a row that says so, and no value (`left_out_column`).
        """
        ...

    def metric_series(
        self,
        experiment_id: ExperimentId,
        *,
        run_id: RunId,
        key: str,
        after: tuple[int, int] | None,
        limit: int,
    ) -> list[models.UnderlyingMetricTableEntry]:
        """
        A page of what a (non-deleted) run logged under `key`: at most `limit` values, by step and then in the order logged.

        `after` is the `(step, id)` of the last value of the page before. Each page is sought from it, so the thousandth costs
        what the first does, and a page stays whole while the run logs more.
        """
        ...

    def summarize_metric_keys(self, experiment_id: ExperimentId) -> list[str]:
        """
        Every metric key logged in an experiment (non-deleted runs), sorted, without fetching values.

        For callers (a column picker, chart suggestions) that only need to know what's *available*
        -- fetching every metric row via `fetch_metrics` for that is needlessly expensive once an
        experiment has any real volume of logged steps. Judging a key's shape is a probe per key, so that is
        `summarize_metric_steps`, for the keys a caller is about to chart and no others.
        """
        ...

    def summarize_metric_steps(
        self, experiment_id: ExperimentId, keys: frozenset[str]
    ) -> list[MetricKeySummary]:
        """
        How many steps each of `keys` logged in a run, at most (see `MetricKeySummary`), judged on the newest runs.

        A key no live run logged comes back with 0. Probes only `keys`, so it costs what asking for them costs.
        """
        ...

    def series_marks(
        self,
        experiment_id: ExperimentId,
        kind: SeriesKind,
        keys: frozenset[str],
        *,
        run_ids: frozenset[RunId] | None,
    ) -> list[SeriesMark]:
        """
        How far each live run's series of each of `keys` has been written; none for a series nothing was logged to.

        What a live page asks before it reads anything: series whose marks have not moved need not be read
        again. One probe per run and key, however long the series are.
        """
        ...

    def fetch_series_bands(
        self, experiment_id: ExperimentId, reads: Sequence[models.SeriesBandRead]
    ) -> list[list[SeriesBand]]:
        """
        For each of `reads`, per live run and group, the spread of its keys' values over a grid of its steps.

        All of them at once, as a panel of a dozen such charts asks for a dozen: a store reads them together.
        `groups` maps each key to the label it is grouped under, so one read gives a band for each class of a family
        of keys (`""` throughout for a single band). A read's grid runs from the first step any of its keys
        logged to the last, which ends the last cell, and is as fine as its `grid` allows. A key counts in a
        cell if its newest write there is a number, however its steps are spaced (a run logged every 50 steps
        still has a value in each cell that holds one of them), and a cell nothing was logged in has no band.
        What is read is what the grid needs, not every step a run trained.
        """
        ...

    def fetch_histograms(
        self,
        experiment_id: ExperimentId,
        *,
        runs: Mapping[str, Set[RunId]],
        max_steps: int,
    ) -> list[models.UnderlyingHistogramTableEntry]:
        """
        The histograms the (non-deleted) runs of each key in `runs` logged under it, thinned to about `max_steps` a run.

        All keys at once, each of its own runs, as each of a panel's charts shows the newest that logged what
        it shows.

        Histograms are logged through `log_metrics`. Thinning happens in the store, before anything is read
        back, so what a chart costs does not grow with how long a run has trained.
        """
        ...

    def summarize_histogram_keys(self, experiment_id: ExperimentId) -> list[str]:
        """Every histogram key logged in an experiment (non-deleted runs), sorted, without fetching any."""
        ...

    def log_hyperparams(self, hyperparams: models.NewHyperParams) -> models.HyperParams:
        """Log hyperparameters to the data store."""
        ...

    def fetch_hyperparams(
        self, experiment_id: ExperimentId, *, run_ids: frozenset[RunId] | None
    ) -> typing.Iterator[models.HyperParams]:
        """Every (non-deleted) run's hyperparameters for an experiment."""
        ...

    def tag_runs(self, run_ids: frozenset[RunId], names: frozenset[str], actor: models.User) -> None:
        """Give `run_ids` the tags `names`, made in each run's project the first time; a run with one keeps it."""
        ...

    def untag_runs(self, run_ids: frozenset[RunId], names: frozenset[str]) -> None:
        """Take the tags `names` off `run_ids`."""
        ...

    def run_tags(self, run_ids: frozenset[RunId]) -> dict[RunId, list[str]]:
        """Each of `run_ids`' tags, by name in order; a run with none is left out."""
        ...

    def search_tags(self, project_id: ProjectId, *, search: str = "", limit: int) -> list[str]:
        """A project's tags with `search` in their name, in order, at most `limit`."""
        ...

    def heartbeat(self, run_id: RunId) -> None:
        """A run's client says it is alive between batches: its `last_seen_at`, and running again if it was lost."""
        ...

    def mark_lost_runs(self, quiet_since: datetime, *, limit: int) -> int:
        """Give up as lost (`UNKNOWN`, `lost_at`) at most `limit` running runs not heard from since `quiet_since`."""
        ...

    def record_run_context(self, context: models.NewRunContext) -> models.RunContext:
        """Record what produced a run, once: the run's first context is kept, and returned again to a later call."""
        ...

    def fetch_run_contexts(
        self, experiment_id: ExperimentId, *, run_ids: frozenset[RunId]
    ) -> list[models.RunContext]:
        """The recorded contexts of those of `run_ids` that are (non-deleted) runs of the experiment and have one."""
        ...

    def has_run_contexts(self, experiment_id: ExperimentId) -> bool:
        """Whether any (non-deleted) run of the experiment recorded a context: what a chart of them is offered by."""
        ...

    def get_or_create_page(
        self,
        page_type: type[models.Page[_Dataframe, _Chart]],
        *,
        run_id: RunId | None = None,
        experiment_id: ExperimentId | None = None,
        project_id: ProjectId | None = None,
        new_page_type: type[models.NewPage[_Dataframe, _Chart]] | None = None,
    ) -> models.Page[_Dataframe, _Chart]:
        """Fetch the pages for a run, experiment, or project."""
        ...

    def update_page(self, page: models.Page[_Dataframe, _Chart]) -> models.Page[_Dataframe, _Chart]:
        """Update a page."""
        ...

    def create_view(
        self,
        page_type: type[models.Page[_Dataframe, _Chart]],
        view: models.NewPage[_Dataframe, _Chart],
    ) -> models.Page[_Dataframe, _Chart]:
        """Save a named, owned view of a page (see `NewPage.owner_id`) as its own page."""
        ...

    def get_view(
        self, page_type: type[models.Page[_Dataframe, _Chart]], view_id: ViewId
    ) -> models.Page[_Dataframe, _Chart] | None:
        """A named view by id, or `None` if there's no such view."""
        ...

    def list_views(self, experiment_id: ExperimentId, viewer_id: UserId) -> list[models.ViewSummary]:
        """The views of an experiment's page visible to `viewer_id`: their own, plus anyone's shared ones."""
        ...

    def delete_view(self, view_id: ViewId, owner_id: UserId) -> None:
        """Delete one of `owner_id`'s views; never anyone else's, nor a shared page."""
        ...

    def create_comparison(
        self,
        page_type: type[models.Page[_Dataframe, _Chart]],
        comparison: models.NewPage[_Dataframe, _Chart],
        run_ids: frozenset[RunId],
    ) -> models.Page[_Dataframe, _Chart]:
        """
        Save a comparison -- a named, owned page scoped to a project -- with `run_ids` as its first members.

        Only the runs of that project that are still there become members (see `add_comparison_runs`), and the
        page and its members are saved together or not at all. Raises if the comparison would hold more runs than
        `DLBOARD_MAX_COMPARISON_RUNS`: the store owns that limit, so that no caller can hold more.
        """
        ...

    def comparison_runs(self, page_id: ViewId) -> list[models.Run]:
        """
        The members of a comparison that are still there, newest first.

        Not a deleted run, nor one of a deleted experiment, nor one of an experiment that has moved to another project.
        """
        ...

    def add_comparison_runs(self, page_id: ViewId, run_ids: frozenset[RunId], *, added_by: UserId) -> int:
        """
        Add `run_ids` to a comparison, and say how many were new.

        Only runs of the comparison's own project that are still there are added; a run that is a member already
        is left as it was. Raises, adding nothing, if the comparison would then hold more runs than it may, counting
        every member it has, deleted or not.
        """
        ...

    def remove_comparison_runs(self, page_id: ViewId, run_ids: frozenset[RunId]) -> None:
        """Take `run_ids` out of a comparison; a run that is not a member is ignored."""
        ...

    def list_comparisons(self, project_id: ProjectId, viewer_id: UserId) -> list[models.ComparisonSummary]:
        """The comparisons of a project visible to `viewer_id`: their own first, then anyone's shared ones, by name."""
        ...

    def search_comparisons(  # noqa: PLR0913 -- one keyword per filter of a comparison list, and its page
        self,
        project_id: ProjectId,
        viewer_id: UserId,
        *,
        name_contains: str = "",
        which: ComparisonFilter = ComparisonFilter.VISIBLE,
        limit: int = 24,
        offset: int = 0,
    ) -> models.ComparisonList:
        """
        A page of the comparisons `list_comparisons` lists (or `which` of them), in its order, and how many matched in all.

        A comparison matches if its name has `name_contains` in it, whatever its case, or it is its id.
        """
        ...

    def search_comparisons_in(
        self, project_ids: Collection[ProjectId], viewer_id: UserId, *, name_contains: str, limit: int
    ) -> list[models.ComparisonSummary]:
        """
        The first `limit` comparisons `viewer_id` may see of any of `project_ids` that match, as `search_comparisons`'s do.

        One read over every project asked for, for a search of all of them as someone types (the Ctrl+K palette).
        """
        ...

    def comparison_summary(self, page_id: ViewId) -> models.ComparisonSummary | None:
        """One comparison as `list_comparisons` lists it, or `None` if there is none (or it is not the viewer's to see)."""
        ...

    def can_change_comparison_runs(self, page_id: ViewId) -> bool:
        """Whether the viewer may add runs to a comparison and take them out: its owner, or an editor of a shared one."""
        ...

    def add_comment(self, comment: models.NewComment) -> models.Comment:
        """Post a note to an experiment's thread, bumping its `notes_revision`."""
        ...

    def list_comments(self, experiment_id: ExperimentId) -> list[models.Comment]:
        """An experiment's notes, oldest first."""
        ...

    def delete_comment(self, comment_id: int, author_id: UserId) -> None:
        """Delete one of `author_id`'s own notes (bumping `notes_revision`); never anyone else's."""
        ...

    def pin_runs(
        self,
        pinned_by: UserId,
        run_ids: frozenset[RunId],
        color: PinColor = PinColor.PLAIN,
    ) -> None:
        """
        Pin `run_ids` for `pinned_by` in `color`.

        A run `pinned_by` already pinned in that colour keeps its pin. Raises for a run that does not exist or has been deleted.
        """
        ...

    def unpin_runs(self, pinned_by: UserId, run_ids: frozenset[RunId], color: PinColor) -> None:
        """Remove `pinned_by`'s pin of `color` from each of `run_ids`; never anyone else's, nor another colour's."""
        ...

    def run_experiments(self, run_ids: frozenset[RunId]) -> dict[RunId, ExperimentId]:
        """The experiment each of `run_ids` is of, whether or not it is deleted; a run that does not exist is left out."""
        ...

    def run_places(self, run_ids: frozenset[RunId]) -> dict[RunId, models.RunPlace]:
        """Where each of `run_ids` lives, in one read; left out: a run that is missing, or deleted with its experiment or project."""
        ...

    def pins_of(
        self, experiment_id: ExperimentId, *, run_ids: frozenset[RunId] | None
    ) -> dict[RunId, list[models.NamedPin]]:
        """The pins on an experiment's (non-deleted) runs, by run, with who pinned each: only `run_ids`' if given, `None` being every run's."""
        ...

    def list_pinned_runs(  # noqa: PLR0913 -- one keyword per filter of the pinned-runs list
        self,
        project_id: ProjectId,
        *,
        colors: frozenset[PinColor] | None = None,
        pinned_by: frozenset[UserId] | None = None,
        experiment_id: ExperimentId | None = None,
        name_contains: str = "",
        limit: int = 25,
        offset: int = 0,
    ) -> models.PinnedRuns:
        """
        A page of a project's pinned (non-deleted) runs, the one pinned last first, and how many runs matched in all.

        A run is listed once however many pins it has, with every one of them. It matches if any of its pins is of
        `colors`, by `pinned_by`, in `experiment_id`, and the run's name (or id) has `name_contains` in it, whatever its
        case, if each is given; `None` for any of them is no filter.
        """
        ...

    def pin_counts(self, project_id: ProjectId) -> dict[PinColor, int]:
        """How many of a project's (non-deleted) runs are pinned in each colour by anyone; a colour nobody used is left out."""
        ...

    def pinned_run_ids(  # noqa: PLR0913 -- the filters of `list_pinned_runs`, and how many runs
        self,
        project_id: ProjectId,
        *,
        colors: frozenset[PinColor] | None = None,
        pinned_by: frozenset[UserId] | None = None,
        experiment_id: ExperimentId | None = None,
        name_contains: str = "",
        limit: int,
    ) -> list[RunId]:
        """
        The runs `list_pinned_runs` would list for these filters, the one pinned last first; at most `limit`.

        The ids alone, for what acts on the runs (opening them as a comparison) and does not draw them.
        """
        ...

    def list_pinners(self, project_id: ProjectId) -> list[models.Pinner]:
        """Who has pinned a run of a project (not a deleted one), by username: the people a pinned-runs filter can offer."""
        ...

    def keep_runs(self, run_ids: frozenset[RunId], actor: models.User) -> None:
        """
        Keep `run_ids`: no retention rule deletes them, and only an owner of their project does.

        A run already kept stays kept by whoever kept it first. Raises for a run that does not exist or has been deleted.
        """
        ...

    def release_runs(self, run_ids: frozenset[RunId], actor: models.User) -> None:
        """Stop keeping `run_ids`; a run not kept is left as it is."""
        ...

    def kept_runs(self, experiment_id: ExperimentId, *, run_ids: frozenset[RunId] | None) -> frozenset[RunId]:
        """Which of an experiment's (non-deleted) runs are kept: only of `run_ids` if given, `None` being any of them."""
        ...

    def get_scoped_settings(self, key: str, project_id: ProjectId) -> models.ScopedSettings:
        """A plugin's setting `key` for a project, and for each of its (non-deleted) experiments that has its own."""
        ...

    def all_scoped_settings(self, key: str) -> dict[ProjectId, models.ScopedSettings]:
        """A plugin's setting `key` of every project that has any (its own, or an experiment's), in one read."""
        ...

    def put_scoped_setting(  # noqa: PLR0913 -- the scope, the value, who writes it, and what it replaces
        self,
        key: str,
        project_id: ProjectId,
        experiment_id: ExperimentId | None,
        value: dict[str, typing.Any] | None,
        actor: models.User,
        *,
        expected: models.ScopedSetting | Overwrite | None = Overwrite.ANYTHING,
    ) -> models.ScopedSetting | None:
        """
        Set a plugin's setting `key` for a project (`experiment_id` of `None`) or one of its experiments; `None` deletes it.

        Raises `ValueError` for an experiment that is not the project's. Who may is the `SettingRule` the plugin registered
        for `key`: with none, no request may read or write it.

        A read-modify-write passes what it read as `expected` (`None`: there was none): if the scope holds anything else
        by then, nothing is written and `SettingConflictError` is raised, so no two writers lose each other's change.
        """
        ...

    def scoped_setting_keys(self) -> dict[str, int]:
        """Every setting key stored, and how many settings (scopes) hold it: what an admin compares with the plugins installed."""
        ...

    def drop_scoped_settings(self, key: str) -> int:
        """Delete every scope's setting `key`, of a plugin no longer installed: how many there were."""
        ...

    def get_users(
        self, user_ids: Collection[UserId] | None = None, *, name_contains: str = "", limit: int | None = None
    ) -> list[models.User]:
        """
        Users, by username.

        Only `user_ids` (every user, for `None`), only those with `name_contains` in their username (whatever its case),
        the first `limit` of them. What a page shows names for asks for those ids, so that it costs what it shows and not
        how many users there are. Every user is every person: dlboard's own (`Principal.system`) only comes by its id.
        """
        ...

    def log_artifact_refs(self, artifacts: Iterable[models.Artifact]) -> None:
        """Log a set of artifacts."""
        ...

    def artifacts_awaiting_thumbnails(self, *, limit: int) -> list[models.Artifact]:
        """At most `limit` artifacts not looked at for a thumbnail yet (`has_thumbnail` `None`), the oldest first (#783)."""
        ...

    def set_thumbnails(self, has_thumbnail: Mapping[int, bool]) -> None:
        """Record, by artifact id, whether each has a thumbnail now."""
        ...

    def count_artifacts_by_ref(self, ref: str) -> int:
        """
        How many artifact rows (deleted or not) already point at `ref`.

        `link_artifacts` is the only way two rows could ever end up sharing one ref -- an ordinary
        upload always writes to a freshly hashed path -- so this is what keeps it from ever
        actually happening: a non-zero count means `ref` already belongs to some other artifact,
        linking it again would let that artifact's owner read (or, on purge, silently orphan) the
        first one's blob.
        """
        ...

    def get_artifact(self, artifact_id: int) -> models.Artifact | None:
        """Get one (non-deleted) artifact by id, or `None` if it doesn't exist (or has been deleted)."""
        ...

    def fetch_artifacts(
        self,
        experiment_id: ExperimentId,
        *,
        keys: frozenset[str] | None = None,
        key_prefixes: frozenset[str] = frozenset(),
        run_ids: frozenset[RunId] | None,
        steps: StepRange | frozenset[int] | None = None,
    ) -> typing.Iterator[models.Artifact]:
        """
        An experiment's (non-deleted) artifact metadata, not bytes.

        Only the artifacts under `keys` and under any key starting with one of `key_prefixes`, if either
        is given -- `keys=None` with no prefixes means every artifact. Only those logged at `steps` (a range, or the
        steps of a set), if given.
        """
        ...

    def artifact_series(
        self,
        experiment_id: ExperimentId,
        *,
        run_id: RunId,
        key: str,
        after: tuple[int | None, int] | None,
        limit: int,
    ) -> list[models.Artifact]:
        """A page of a run's (non-deleted) artifacts under `key`, by step, as `metric_series` pages its values."""
        ...

    def fetch_artifacts_at(
        self, experiment_id: ExperimentId, reads: Sequence[models.ArtifactRead]
    ) -> list[list[models.Artifact]]:
        """
        For each of `reads`, the (non-deleted) artifacts under its keys and prefixes at the steps it names of each run.

        All of them at once, as a panel of a dozen image charts asks for a dozen, each at steps of its own: a
        store reads them together.
        """
        ...

    def artifact_steps(
        self, experiment_id: ExperimentId, *, keys: frozenset[str], run_ids: frozenset[RunId] | None
    ) -> dict[str, dict[RunId, list[int]]]:
        """
        The steps each run logged a (non-deleted) artifact at under each of `keys`, in order, by key and run.

        What a chart that shows one step at a time (an image chart's slider) can go to, read without the artifacts.
        """
        ...

    def artifact_ends(
        self,
        experiment_id: ExperimentId,
        *,
        keys: frozenset[str] = frozenset(),
        key_prefixes: frozenset[str] = frozenset(),
        run_ids: frozenset[RunId] | None,
    ) -> dict[tuple[RunId, str], StepRange]:
        """
        The first and last step each run logged a (non-deleted) artifact at, by run and key.

        Under each of `keys`, and each key that starts with a prefix: two probes for each, however many steps
        there are.
        """
        ...

    def artifact_family_marks(
        self, experiment_id: ExperimentId, key_prefixes: frozenset[str], *, run_ids: frozenset[RunId] | None
    ) -> dict[str, list[FamilyMark]]:
        """As `series_marks`, by prefix, of all a run logged under the keys that start with each of `key_prefixes`."""
        ...

    def summarize_artifact_keys(self, experiment_id: ExperimentId) -> list[models.Artifact]:
        """
        An experiment's latest (non-deleted) artifact under each key, sorted by key.

        For callers that need only what's *available* -- which keys, and what kind of thing each holds --
        where `fetch_artifacts` would read an artifact for every step an experiment logged.
        """
        ...

    def delete_project(self, project_id: ProjectId, actor: models.User) -> None:
        """Soft-delete a project and cascade to its experiments, runs, and artifacts. Requires `Scope.PROJECT_DELETE`."""
        ...

    def restore_project(self, project_id: ProjectId, actor: models.User) -> None:
        """Restore a soft-deleted project and everything deleted with it. Requires `Scope.RESTORE`."""
        ...

    def purge_project(self, project_id: ProjectId, actor: models.User, *, pace: Pace | None = None) -> None:
        """
        Permanently delete an already soft-deleted project. Requires `Scope.PURGE`.

        The rows of its runs that can number in the millions (metrics, histograms, artifacts) go in chunks, each its own
        transaction entered through `pace`, so that no one run holds the database for as long as it is big.
        """
        ...

    def delete_experiment(self, experiment_id: ExperimentId, actor: models.User) -> None:
        """Soft-delete an experiment and cascade to its runs and artifacts. Requires `Scope.EXPERIMENT_DELETE`."""
        ...

    def restore_experiment(self, experiment_id: ExperimentId, actor: models.User) -> None:
        """Restore a soft-deleted experiment and everything deleted with it. Requires `Scope.RESTORE`."""
        ...

    def purge_experiment(
        self, experiment_id: ExperimentId, actor: models.User, *, pace: Pace | None = None
    ) -> None:
        """Permanently delete an already soft-deleted experiment, in chunks as `purge_project` does. Requires `Scope.PURGE`."""
        ...

    def merge_projects(
        self, source_id: models.ProjectId, target_id: models.ProjectId, actor: models.User
    ) -> None:
        """
        Move everything of project `source_id` into `target_id`, then delete the emptied source for good.

        Its experiments move over, and a live one named as one of the target's is merged into the target's
        (`merge_experiments`). Its members and pending invites keep at least the role they had, on the target; so does
        everyone (`everyone_role`). Its tags and comparisons move over; its own plugin settings are dropped, the target's
        standing. One transaction, recorded in the audit log. Raises `MergeRefusedError` before changing anything if a
        merging experiment has a run still running.
        """
        ...

    def merge_experiments(self, source_id: ExperimentId, target_id: ExperimentId, actor: models.User) -> None:
        """
        Move every run, note and view of experiment `source_id` into `target_id`, then delete the emptied source for good.

        The two must be of one project. Trashed runs move too. The target's shared layout and plugin settings stand; the source's are dropped. One transaction, recorded in the
        audit log. Raises `MergeRefusedError` if a run of the source is still running, or the two aren't of one project.
        """
        ...

    def delete_run(self, run_id: RunId, actor: models.User) -> None:
        """Soft-delete a run and cascade to its artifacts. Requires `Scope.RUN_DELETE`."""
        ...

    def delete_runs(
        self, run_ids: frozenset[RunId], actor: models.User, *, spare_kept: bool = False
    ) -> frozenset[RunId]:
        """
        Soft-delete each of `run_ids` as `delete_run` does: the ids it deleted. Requires `Scope.RUN_DELETE`.

        Every id is checked before any run is deleted, so a bad one refuses the call with nothing deleted. One someone
        else deletes after that check is deleted all the same, and only left out of the ids returned. With `spare_kept`
        a kept run is left alone (decided by the statement that deletes, not by an earlier read), and is not among the
        ids returned.
        """
        ...

    def restore_run(self, run_id: RunId, actor: models.User) -> None:
        """Restore a soft-deleted run and everything deleted with it. Requires `Scope.RESTORE`."""
        ...

    def purge_run(self, run_id: RunId, actor: models.User, *, pace: Pace | None = None) -> None:
        """Permanently delete an already soft-deleted run, in chunks as `purge_project` does. Requires `Scope.PURGE`."""
        ...

    def delete_artifact(self, artifact_id: int, actor: models.User) -> None:
        """Soft-delete a single artifact. Requires `Scope.ARTIFACT_DELETE`."""
        ...

    def restore_artifact(self, artifact_id: int, actor: models.User) -> None:
        """Restore a soft-deleted artifact. Requires `Scope.RESTORE`."""
        ...

    def purge_artifact(self, artifact_id: int, actor: models.User) -> None:
        """Permanently delete an already soft-deleted artifact. Requires `Scope.PURGE`."""
        ...

    def list_deleted_projects(self, limit: int = 100, offset: int = 0) -> typing.Iterator[models.Project]:
        """List soft-deleted projects, most recently deleted first, for a trash/admin view."""
        ...

    def list_deleted_experiments(
        self, limit: int = 100, offset: int = 0
    ) -> typing.Iterator[models.Experiment]:
        """List soft-deleted experiments, most recently deleted first, for a trash/admin view."""
        ...

    def list_deleted_runs(self, limit: int = 100, offset: int = 0) -> typing.Iterator[models.Run]:
        """List soft-deleted runs, most recently deleted first, for a trash/admin view."""
        ...

    def list_deleted_artifacts(self, limit: int = 100, offset: int = 0) -> typing.Iterator[models.Artifact]:
        """List soft-deleted artifacts, most recently deleted first, for a trash/admin view."""
        ...

    def list_audit_log(
        self, actor: models.User, limit: int = 100, offset: int = 0
    ) -> typing.Iterator[models.AuditLogEntry]:
        """List audit log entries, most recent first, for a trash/admin view. Requires `Scope.AUDIT_LOG_READ`."""
        ...

    def trashed_before(self, entity_type: models.EntityType, cutoff: datetime, *, limit: int) -> list[int]:
        """What of `entity_type` has been in the Trash since before `cutoff`, longest first: at most `limit` ids."""
        ...


class ArtifactStore(typing.Protocol[_P]):
    """An artifact store for files and arbitrary byte-like data."""

    @classmethod
    def get_or_create(cls, *args: _P.args, **kwargs: _P.kwargs) -> Self:
        """Initialize a data store."""
        ...

    def log_artifacts(self, artifacts: Iterable[tuple[models.NewArtifact, FileStorage]]) -> None:
        """Log a set of artifacts, each paired with its own uploaded file."""
        ...

    def link_artifacts(self, links: Iterable[tuple[models.NewArtifact, AnyUrl]]) -> list[models.Artifact]:
        """
        Register a set of artifacts already stored at their given ref, with no bytes moved.

        Raises `UnservableArtifactRefError` for any ref this store won't serve (outside its own space
        and not on an allowlist, or nothing actually stored there yet) -- checked for the whole
        batch before any of it is registered, the
        same all-or-nothing way `DataStore.log_artifact_refs` treats artifacts it must reject outright.
        """
        ...

    def download_artifact(self, ref: AnyUrl, size: ArtifactSize = ArtifactSize.ORIGINAL) -> Response:
        """Download an artifact given a url: the blob at `ref`, or the thumbnail stored beside it (#783)."""
        ...

    def read_artifact(self, ref: AnyUrl, *, limit: int) -> bytes | None:
        """
        The first `limit` bytes of the blob at `ref`, for the server itself to read (a diff it pages through).

        `None` if this store cannot read it: a ref it only links to, or one whose blob is gone.
        """
        ...

    def delete_artifact(self, ref: AnyUrl) -> None:
        """Permanently delete one artifact blob. Idempotent -- a blob that's already gone is not an error."""
        ...
