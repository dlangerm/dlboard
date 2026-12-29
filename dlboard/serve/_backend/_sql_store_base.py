"""The generic base class for a sql data store."""

from __future__ import annotations

import enum
import itertools
import json
import math
from abc import ABC, abstractmethod
from collections import Counter
from contextlib import contextmanager, nullcontext
from datetime import datetime
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, Literal, cast

import numpy as np
import pendulum
import sqlalchemy as sa
from pydantic import BaseModel
from structlog.stdlib import get_logger

from dlboard import models
from dlboard._telemetry.traces import SpanKind, span
from dlboard.serve import sql
from dlboard.serve._backend._app_state import APP_STATE_ROW_ID, AppState
from dlboard.serve._backend._comparison_settings import ComparisonSettings
from dlboard.serve._backend._foreign_keys import ForeignKey, ForeignKeyKind
from dlboard.serve._backend._metric_frame import MetricFrame, MetricKeySummary, MetricRow
from dlboard.serve._backend._metric_read_settings import MetricReadSettings
from dlboard.serve._backend._metric_slices import NEGLIGIBLE, Slices, reach, sliced_rows
from dlboard.serve._backend._purge_work import blob_deletion
from dlboard.serve._backend._schema_upgrade import run_migrations
from dlboard.serve._backend._series_marks import FamilyMark, SeriesKind, SeriesMark
from dlboard.serve._custodian._models import RunEnded, WorkItem
from dlboard.serve._custodian._sql import TASK_TABLES, TASK_UNIQUE_COLUMNS, SQLTaskStore

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Generator, Iterable, Iterator, Mapping, Sequence, Set

    from dlboard.serve._backend._sql import AnyRow


_log = get_logger(__name__)

SCHEMA_PREP_OPTION: Final = "dlboard_schema_prep"
"""
Execution option marking the one transaction that creates/migrates the schema (`SQLStoreBase.__init__`).

A dialect's engine setup (e.g. sqlite's, which otherwise can't tell this transaction apart from an
ordinary query at `begin()` time) reads this via `conn.get_execution_options()` to take a stronger
lock for just this one transaction, instead of paying for it on every query for the engine's whole
lifetime.
"""

_OWNS = ForeignKeyKind.OWNERSHIP

_IN_BATCH: Final = 500
"""How many ids or rows one statement binds: they are bound values, and a database allows only so many in a statement."""

_SEEN_EVERY: Final = pendulum.duration(seconds=30)
"""How often at most a run's `last_seen_at` is written: far within the time a run takes to be given up as lost."""


class _Touch(enum.Enum):
    """What changed in an experiment, for the counter a live page polls to notice it (`SQLStoreBase._touch`)."""

    ACTIVITY = enum.auto()
    """Something was logged to it: `revision` moves on, and `last_activity_at` is now."""
    VIEW = enum.auto()
    """Something its page shows that is not activity, a run's pin say: `revision` alone moves on."""
    NOTES = enum.auto()
    """Its notes: `notes_revision` moves on, which an open notes thread polls."""


_PURGE_CHUNK: Final = 10_000
"""
How many rows of a metrics or histograms table a purge deletes in one transaction. Measured on SQLite, which refuses every
other writer for as long as one holds the lock: about 3 to 10 microseconds a row, so a chunk holds the database for 30 to
100 milliseconds.
"""

_PURGE_ARTIFACT_CHUNK: Final = 1_000
"""As `_PURGE_CHUNK`, for artifacts: each costs about ten times a metric row, as its blob's work item is queued with it."""

_STRIDE_DOUBLINGS: Final = 32
"""How many powers of two `fetch_histograms` can thin by: far more steps than any run will ever log."""


_STEPS_AT_ONCE: Final = 20_000
"""How many steps of runs one statement of `fetch_artifacts_at` names: about 400 KB of it (see `_named`)."""

_UNCACHED: Final[Mapping[str, Any]] = {"compiled_cache": None}
"""How a statement built on `_named` is executed: see `_execute`."""

# Declares every column's foreign key relationship: what it references, and whether it's OWNERSHIP
# (the parent in the delete/restore/purge hierarchy -- gets a real `ON DELETE CASCADE`, and is what
# `_cascade_targets` walks) or plain ATTRIBUTION (e.g. `created_by`, never cascades). This is the
# single source of truth for both SQL schema generation and cascade behavior -- see
# `_foreign_keys.py` -- so a new owned table only ever needs one entry here, not one hardcoded
# cascade list per delete/restore/purge entry point.
FOREIGN_KEYS: dict[type[BaseModel], dict[str, ForeignKey]] = {
    models.Project: {
        "created_by": ForeignKey(models.User),
        "deleted_by": ForeignKey(models.User),
    },
    models.Experiment: {
        "project_id": ForeignKey(models.Project, _OWNS),
        "created_by": ForeignKey(models.User),
        "deleted_by": ForeignKey(models.User),
    },
    models.Run: {
        "experiment_id": ForeignKey(models.Experiment, _OWNS),
        "created_by": ForeignKey(models.User),
        "kept_by": ForeignKey(models.User),
        "deleted_by": ForeignKey(models.User),
    },
    models.UnderlyingMetricTableEntry: {
        "experiment_id": ForeignKey(models.Experiment),  # denormalized convenience, not an ownership edge
        "run_id": ForeignKey(models.Run, _OWNS),
    },
    models.UnderlyingHistogramTableEntry: {
        "experiment_id": ForeignKey(models.Experiment),
        "run_id": ForeignKey(models.Run, _OWNS),
    },
    models.HyperParams: {
        "experiment_id": ForeignKey(models.Experiment),
        "run_id": ForeignKey(models.Run, _OWNS),
    },
    models.RunContext: {
        "experiment_id": ForeignKey(models.Experiment),
        "run_id": ForeignKey(models.Run, _OWNS),
    },
    models.Tag: {"project_id": ForeignKey(models.Project, _OWNS)},
    models.RunTag: {
        "run_id": ForeignKey(models.Run, _OWNS),
        "tag_id": ForeignKey(models.Tag, _OWNS),
        "experiment_id": ForeignKey(
            models.Experiment
        ),  # denormalized convenience, as a pin's: not an ownership edge
        "tagged_by": ForeignKey(models.User),
    },
    models.Artifact: {
        "experiment_id": ForeignKey(models.Experiment),
        "run_id": ForeignKey(models.Run, _OWNS),
        "created_by": ForeignKey(models.User),
        "deleted_by": ForeignKey(models.User),
    },
    models.Page: {
        "run_id": ForeignKey(models.Run, _OWNS),
        "experiment_id": ForeignKey(models.Experiment, _OWNS),
        "project_id": ForeignKey(models.Project, _OWNS),
    },
    models.Comment: {
        "experiment_id": ForeignKey(models.Experiment, _OWNS),
        "author_id": ForeignKey(models.User),
    },
    models.RunPin: {
        "run_id": ForeignKey(models.Run, _OWNS),
        "experiment_id": ForeignKey(
            models.Experiment
        ),  # denormalized convenience, like the per-step tables: not an ownership edge
        "pinned_by": ForeignKey(models.User),
    },
    models.ComparisonRun: {
        "page_id": ForeignKey(models.Page, _OWNS),
        "run_id": ForeignKey(models.Run, _OWNS),
        "added_by": ForeignKey(models.User),
    },
    models.AuditLogEntry: {"user_id": ForeignKey(models.User)},
    models.ArtifactPurgeTask: {"requested_by": ForeignKey(models.User)},
    models.ProjectGrant: {
        "project_id": ForeignKey(models.Project, _OWNS),
        "user_id": ForeignKey(models.User),
    },
    models.ScopedSetting: {
        "project_id": ForeignKey(models.Project, _OWNS),
        "experiment_id": ForeignKey(models.Experiment, _OWNS),
        "updated_by": ForeignKey(models.User),
    },
    models.ApiToken: {"user_id": ForeignKey(models.User), "run_id": ForeignKey(models.Run, _OWNS)},
    models.PasswordCredential: {"user_id": ForeignKey(models.User)},
    models.RefreshCredential: {"user_id": ForeignKey(models.User)},
    models.ProjectInvite: {
        "project_id": ForeignKey(models.Project, _OWNS),
        "invited_by": ForeignKey(models.User),
    },
}

# One unique constraint per tuple. A grant's grantee columns are each nullable (exactly one is set),
# and SQL treats NULLs as distinct, so a user grant and a group grant on one project never collide.
UNIQUE_COLUMNS: dict[type[BaseModel], list[tuple[str, ...]]] = {
    models.User: [("username",), ("issuer", "subject")],
    models.ProjectGrant: [("project_id", "user_id"), ("project_id", "group")],
    models.ApiToken: [("token_id",)],
    models.PasswordCredential: [("user_id",)],
    models.RefreshCredential: [("user_id",)],
    models.ProjectInvite: [("project_id", "email")],
    models.RunPin: [("run_id", "pinned_by", "color")],
    models.ComparisonRun: [("page_id", "run_id")],
    models.RunContext: [("run_id",)],
    models.Tag: [("project_id", "name")],
    models.RunTag: [("run_id", "tag_id")],
    **TASK_UNIQUE_COLUMNS,
}

# Dependency order: every table appears after the tables its foreign keys point to.
TABLES: tuple[type[BaseModel], ...] = (
    AppState,
    models.User,
    models.PasswordCredential,
    models.RefreshCredential,
    models.Project,
    models.ProjectGrant,
    models.ProjectInvite,
    models.Experiment,
    models.Run,
    models.ApiToken,
    models.UnderlyingMetricTableEntry,
    models.UnderlyingHistogramTableEntry,
    models.HyperParams,
    models.RunContext,
    models.Tag,
    models.RunTag,
    models.Artifact,
    models.Page,
    models.Comment,
    models.RunPin,
    models.ComparisonRun,
    models.AuditLogEntry,
    models.ArtifactPurgeTask,
    *TASK_TABLES,
    models.ScopedSetting,
)

# The entities a user can soft-delete/restore -- the only tables with `deleted_at`/`deleted_by`.
# Metrics, hyperparameters, and pages aren't in this set even though they're cascade-owned (see
# `FOREIGN_KEYS`): they have no `deleted_at` column of their own, so `_cascade_targets` is asked to
# stop descending into them for soft-delete/restore purposes -- purge (a hard delete) still reaches
# them, via `ON DELETE CASCADE`, without needing this restriction.
SOFT_DELETABLE: frozenset[type[BaseModel]] = frozenset(
    {models.Project, models.Experiment, models.Run, models.Artifact}
)

type CascadePath = tuple[tuple[type[BaseModel], str], ...]
"""
The ownership edges from a cascade's root down to one descendant table, root-most first: each is
`(table, its foreign-key column pointing at the previous table)`. The last one is the descendant.
"""


def _cascade_targets(
    root: type[BaseModel], *, within: frozenset[type[BaseModel]] | None = None
) -> list[CascadePath]:
    """
    Breadth-first walk of the `OWNERSHIP` foreign-key graph (see `FOREIGN_KEYS`) starting at `root`.

    Returns the path to every descendant table. `within`, if given, prunes the walk to only
    tables in that set (e.g. `SOFT_DELETABLE`) -- a table outside it is skipped entirely, neither
    returned nor recursed into, since it and everything under it are irrelevant to why `within`
    was passed (e.g. `Page` has no `deleted_at` to filter on, so a soft-delete/restore cascade must
    never touch it even though it's directly owned by `Project`).

    This is the single place "what belongs to what" is resolved for soft-delete/restore cascades
    and for purge's audit-log counts: adding a new owned table to `FOREIGN_KEYS` is enough for it to
    participate correctly everywhere this is used, with no other code to update.
    """
    edges = [
        (child, column, fk.references)
        for child, columns in FOREIGN_KEYS.items()
        for column, fk in columns.items()
        if fk.kind is ForeignKeyKind.OWNERSHIP
    ]
    results: list[CascadePath] = []
    frontier: list[tuple[type[BaseModel], CascadePath]] = [(root, ())]
    while frontier:
        parent, path = frontier.pop(0)
        for child, column, parent_model in edges:
            if parent_model is not parent or (within is not None and child not in within):
                continue
            child_path = (*path, (child, column))
            results.append(child_path)
            frontier.append((child, child_path))
    return results


def _referencing(model: type[BaseModel]) -> list[tuple[type[BaseModel], str]]:
    """
    Every `(table, column)` of `FOREIGN_KEYS` pointing at `model`'s rows, of either kind: what a merge moves.

    Read from `FOREIGN_KEYS`, as the cascades are, so a table added there that names an experiment or a project moves with
    a merge, with no other code to update.
    """
    return [
        (child, column)
        for child, columns in FOREIGN_KEYS.items()
        for column, fk in columns.items()
        if fk.references is model
    ]


_MERGEABLE: Final[Mapping[type[BaseModel], models.EntityType]] = {
    models.Project: models.EntityType.PROJECT,
    models.Experiment: models.EntityType.EXPERIMENT,
}
"""What can be merged into another of its kind, and what the audit log calls it."""


def _greater(held: str | None, other: str | None) -> str | None:
    """Of two stored roles (`ProjectRole` values, `None` for none), the one that grants more."""
    roles = [models.ProjectRole(role) for role in (held, other) if role is not None]
    return max(roles, key=list(models.ProjectRole).index).value if roles else None


type PageScopeField = Literal["run_id", "experiment_id", "project_id"]
"""The column a `Page` is scoped by -- typed, not a bare `str`, so only these three ever reach a query."""

PAGE_SCOPE_FIELDS: tuple[PageScopeField, ...] = ("run_id", "experiment_id", "project_id")


def _resolve_page_scope(
    *,
    run_id: models.RunId | None,
    experiment_id: models.ExperimentId | None,
    project_id: models.ProjectId | None,
) -> tuple[PageScopeField, int]:
    """
    Resolve the single scope (run, experiment, or project) a page belongs to.

    A page is always owned by exactly one of these three ids; this validates that
    invariant and returns the owning field name paired with its id.
    """
    scopes: dict[PageScopeField, int | None] = {
        "run_id": run_id,
        "experiment_id": experiment_id,
        "project_id": project_id,
    }
    owned: dict[PageScopeField, int] = {field: id_ for field, id_ in scopes.items() if id_ is not None}
    if len(owned) != 1:
        msg = "Exactly one of run, experiment, or project must be defined."
        raise ValueError(msg)
    return next(iter(owned.items()))


def build_metadata(schema: str | None = None) -> tuple[sa.MetaData, dict[type[BaseModel], sa.Table]]:
    """
    Declare every table (and the indexes not implied by a column alone) on one `MetaData`.

    The one place the full schema is assembled from the pydantic models -- used both to build a
    concrete store's live tables and, with `schema=None`, as the `target_metadata` the `migrations/`
    env imports to autogenerate future revisions against.
    """
    metadata = sa.MetaData(schema=schema)
    tables: dict[type[BaseModel], sa.Table] = {}
    for model in TABLES:
        tables[model] = sql.table_for(
            model, metadata, tables, FOREIGN_KEYS.get(model), UNIQUE_COLUMNS.get(model)
        )
    runs, hyperparams, metrics, histograms, artifacts, pages, run_pins, comparison_runs = (
        tables[m]
        for m in (
            models.Run,
            models.HyperParams,
            models.UnderlyingMetricTableEntry,
            models.UnderlyingHistogramTableEntry,
            models.Artifact,
            models.Page,
            models.RunPin,
            models.ComparisonRun,
        )
    )
    # `sa.Index(...)` registers itself onto its columns' table/metadata on construction, so building
    # these is enough to make them part of `metadata` -- nothing further needs to reference them.
    #
    # Every read of a per-step table is one experiment's (`fetch_*`, `summarize_*`), so each leads with
    # `experiment_id`, then walks one key's runs and their steps in order -- an index that leads with
    # anything else is one Postgres can only scan whole.
    for name, per_step in (
        ("idx_metric_lookup", metrics),
        ("idx_histogram_lookup", histograms),
        ("idx_artifact_lookup", artifacts),
    ):
        sa.Index(name, per_step.c.experiment_id, per_step.c.key, per_step.c.run_id, per_step.c.step)
    # Deleting or purging a run finds its rows by `run_id`, which nothing above leads with.
    for name, per_step in (
        ("idx_metric_run", metrics),
        ("idx_histogram_run", histograms),
        ("idx_artifact_run", artifacts),
    ):
        sa.Index(name, per_step.c.run_id)
    # The artifacts the thumbnail backfill has still to look at (#783): only those logged before thumbnails were made, as
    # the writer says of every one it stores whether it has one, so an upload is never written to it.
    pending = artifacts.c.has_thumbnail.is_(None)
    sa.Index("idx_Artifact_thumbnail_pending", artifacts.c.id, sqlite_where=pending, postgresql_where=pending)
    sa.Index("idx_hyperparams_experiment", hyperparams.c.experiment_id, hyperparams.c.run_id)
    # Whether any of an experiment's runs recorded a context, without reading every experiment's.
    run_contexts = tables[models.RunContext]
    sa.Index("idx_RunContext_experiment", run_contexts.c.experiment_id, run_contexts.c.run_id)
    for field in PAGE_SCOPE_FIELDS:
        # At most one *shared* page (owner_id NULL) per scope -- exactly what `get_or_create_page`
        # relies on to make its own check-then-insert race-safe.
        sa.Index(
            f"idx_Page_shared_{field}",
            pages.c[field],
            unique=True,
            sqlite_where=pages.c.owner_id.is_(None),
            postgresql_where=pages.c.owner_id.is_(None),
        )
    # A project's pins are found by the experiments of the project, then each experiment's by when it was pinned.
    sa.Index("idx_RunPin_experiment", run_pins.c.experiment_id, run_pins.c.pinned_at)
    # A project's comparisons are listed by project and owner; the unique `(page_id, run_id)` already indexes a comparison's
    # members, and purging a run finds the comparisons it is in by `run_id`, which that does not lead with.
    sa.Index("idx_Page_project", pages.c.project_id, pages.c.owner_id)
    sa.Index("idx_ComparisonRun_run", comparison_runs.c.run_id)
    # A sign-in finds the invites to its verified email, which the unique `(project_id, email)` does not lead with.
    sa.Index("idx_ProjectInvite_email", tables[models.ProjectInvite].c.email)
    # A custodian claims the longest due of one kind of work item.
    work = tables[WorkItem]
    sa.Index("idx_WorkItem_due", work.c.kind, work.c.due_at)
    # A retention rule walks an experiment's live runs from either end, without reading its Trash, which it fills from the
    # oldest end; an experiment's kept runs, few, are found without reading its runs, which nothing bounds.
    live, kept = runs.c.deleted_at.is_(None), runs.c.kept_at.is_not(None)
    sa.Index(
        "idx_Run_live", runs.c.experiment_id, runs.c.created_at, sqlite_where=live, postgresql_where=live
    )
    sa.Index("idx_Run_kept", runs.c.experiment_id, sqlite_where=kept, postgresql_where=kept)
    # The runs still running, by when they were last heard from: what the sweep for lost runs reads, without the rest.
    running = sa.and_(runs.c.status == models.RunStatus.RUNNING.value, live)
    sa.Index("idx_Run_running", runs.c.last_seen_at, sqlite_where=running, postgresql_where=running)
    # A tag's runs of an experiment, which is how a list is filtered by it; a run's tags by its unique `(run_id, tag_id)`.
    run_tags = tables[models.RunTag]
    sa.Index("idx_RunTag_tag", run_tags.c.tag_id, run_tags.c.experiment_id)
    # A project's live experiments, the newest first, a page at a time (the project page's cards), without reading every
    # other project's: nothing else leads with `project_id`.
    experiments, live_experiment = tables[models.Experiment], tables[models.Experiment].c.deleted_at.is_(None)
    sa.Index(
        "idx_Experiment_project",
        experiments.c.project_id,
        experiments.c.created_at,
        sqlite_where=live_experiment,
        postgresql_where=live_experiment,
    )
    # One setting a key and scope: a project's own (experiment_id NULL, which a plain unique constraint lets repeat,
    # NULLs being distinct) and each experiment's.
    scoped = tables[models.ScopedSetting]
    own, experiment_own = scoped.c.experiment_id.is_(None), scoped.c.experiment_id.is_not(None)
    sa.Index(
        "idx_ScopedSetting_project",
        scoped.c.key,
        scoped.c.project_id,
        unique=True,
        sqlite_where=own,
        postgresql_where=own,
    )
    sa.Index(
        "idx_ScopedSetting_experiment",
        scoped.c.key,
        scoped.c.project_id,
        scoped.c.experiment_id,
        unique=True,
        sqlite_where=experiment_own,
        postgresql_where=experiment_own,
    )
    # What has been in the Trash longest, without reading what is not in it, which is nearly everything.
    for model in sorted(SOFT_DELETABLE, key=lambda m: m.__name__):
        table = tables[model]
        deleted = table.c.deleted_at.is_not(None)
        sa.Index(
            f"idx_{model.__name__}_deleted",
            table.c.deleted_at,
            sqlite_where=deleted,
            postgresql_where=deleted,
        )
    return metadata, tables


def _scopes(rows: Iterable[models.ScopedSetting]) -> models.ScopedSettings:
    """One project's setting rows, as its own and each experiment's."""
    rows = list(rows)
    return models.ScopedSettings(
        project=next((r for r in rows if r.experiment_id is None), None),
        experiments={r.experiment_id: r for r in rows if r.experiment_id is not None},
    )


def _earlier(runs: sa.Table, created_at: datetime, row_id: int) -> sa.ColumnElement[bool]:
    """
    Which runs come before `(created_at, row_id)` in the order `get_runs` lists them: older, or created at once, lower.

    The plain bound on `created_at` is what an index on it seeks from; the rest only settles ties at that one time.
    """
    return sa.and_(
        runs.c.created_at <= created_at,
        sa.or_(runs.c.created_at < created_at, runs.c.id < row_id),
    )


def _after_step(table: sa.Table, after: tuple[int, int] | None) -> list[sa.ColumnElement[bool]]:
    """
    What keeps the rows of a per-step table after `(step, id)`, in the order a series is paged in: none, for the first page.

    The plain bound on `step` is what the `(experiment_id, key, run_id, step)` index seeks from; the rest settles a step
    logged more than once.
    """
    if after is None:
        return []
    step, row = after
    return [table.c.step >= step, sa.or_(table.c.step > step, table.c.id > row)]


def _runs_among(
    column: sa.ColumnElement[int], run_ids: frozenset[models.RunId] | None
) -> list[sa.ColumnElement[bool]]:
    """What limits a query to the runs `run_ids` names, if it is limited to any: `None` is every run of the experiment."""
    return [] if run_ids is None else [column.in_(run_ids)]


def _trashable(kind: models.EntityType) -> type[BaseModel]:
    """The model of the table that entities of `kind` are in, each of which the Trash can hold."""
    match kind:
        case models.EntityType.PROJECT:
            return models.Project
        case models.EntityType.EXPERIMENT:
            return models.Experiment
        case models.EntityType.RUN:
            return models.Run
        case models.EntityType.ARTIFACT:
            return models.Artifact


type _LastSteps = Mapping[tuple[models.RunId, models.ExperimentId, str], int]
"""The last step a batch wrote of each series in it, by the series' run, experiment and key."""


def _last_steps(written: Iterable[tuple[tuple[models.RunId, models.ExperimentId, str], int]]) -> _LastSteps:
    """The last of the steps `written` of each series."""
    last: dict[tuple[models.RunId, models.ExperimentId, str], int] = {}
    for series, step in written:
        last[series] = max(step, last.get(series, step))
    return last


def _in_batches[I: int](ids: Iterable[I]) -> Iterator[list[I]]:
    """`ids` in sorted batches of `_IN_BATCH`, for a statement that binds each of them."""
    return (list(batch) for batch in itertools.batched(sorted(ids), _IN_BATCH))


def _name_matches(runs: sa.Table, name_contains: str) -> list[sa.ColumnElement[bool]]:
    """What keeps the runs whose name has `name_contains` in it (whatever its case) or whose id it is, if it is any."""
    searched = name_contains.strip()
    if not searched:
        return []
    return [
        sa.or_(
            sa.func.lower(runs.c.name).contains(searched.lower(), autoescape=True),
            runs.c.id == int(searched) if searched.isdigit() else sa.false(),
        )
    ]


def _among_keys(column: sa.ColumnElement[str], keys: frozenset[str] | None) -> list[sa.ColumnElement[bool]]:
    """
    What limits a query to the `keys` named, if it is limited to any: `None` is every key.

    The names are written into the statement rather than bound: thousands of them would pass the number of
    parameters one statement may bind (32,766 on some SQLite builds, 65,535 on Postgres).
    """
    if keys is None:
        return []
    return [
        column.in_(sa.bindparam(None, sorted(keys), type_=sa.String, expanding=True, literal_execute=True))
    ]


def _as_stored(metrics: sa.Table) -> list[sa.ColumnElement[Any]]:
    """
    The columns of a `MetricRow`, the timestamp left as it is stored.

    `MetricFrame.from_rows` has to read it as a column of timestamps anyway, and parsing each one here as well
    (the column type does) was a third of what a read of every row cost.
    """
    stored = sa.type_coerce(metrics.c.timestamp_utc, sa.types.NullType()).label("timestamp_utc")
    return [stored if name == "timestamp_utc" else metrics.c[name] for name in MetricRow._fields]


def _at_a_step(table: sa.Table) -> list[sa.ColumnElement[bool]]:
    """What keeps the rows of a per-step table logged at a step: every one but an artifact's may be left without."""
    return [table.c.step.is_not(None)] if table.c.step.nullable else []


def _live_runs(runs: sa.Table, experiment_id: models.ExperimentId) -> list[sa.ColumnElement[bool]]:
    """What selects an experiment's runs that are not soft-deleted."""
    return [runs.c.experiment_id == experiment_id, runs.c.deleted_at.is_(None)]


def _series(
    table: sa.FromClause,
    experiment_id: models.ExperimentId,
    key: sa.ColumnElement[str],
    run_id: sa.ColumnElement[int],
) -> list[sa.ColumnElement[bool]]:
    """What selects one run's rows under `key` in a per-step `table`: a prefix of its `(experiment_id, key, run_id, step)` index."""
    return [table.c.experiment_id == experiment_id, table.c.key == key, table.c.run_id == run_id]


def _is_number(value: sa.ColumnElement[float | None]) -> sa.ColumnElement[bool]:
    """
    Whether `value` is a number: not `NULL`, and not `NaN`.

    Postgres sorts `NaN` above every number, `+inf` included. (SQLite stores a `NaN` as `NULL` to begin with.)
    """
    return value <= math.inf


def _distinct_keys(table: sa.Table, experiment_id: models.ExperimentId) -> sa.CTE:
    """
    Every key a per-step `table` holds for an experiment, ascending, found by one index probe per key.

    A loose index scan: a recursive query that hops from each key to the next one in the table's
    `(experiment_id, key, ...)` index, so the work depends on how many keys there are, never on how many
    rows each one has. `SELECT DISTINCT key` reads (and sorts) every row. The last row is a `NULL` key,
    the hop past the final one.
    """
    in_experiment = table.c.experiment_id == experiment_id
    keys = sa.select(sa.func.min(table.c.key).label("key")).where(in_experiment).cte("keys", recursive=True)
    next_key = (
        sa.select(sa.func.min(table.c.key)).where(in_experiment, table.c.key > keys.c.key).scalar_subquery()
    )
    return keys.union_all(sa.select(next_key).where(keys.c.key.is_not(None)))


def _keys_under(
    artifacts: sa.Table,
    experiment_id: models.ExperimentId,
    keys: frozenset[str],
    key_prefixes: frozenset[str],
    dialect: sa.Dialect,
) -> sa.Subquery:
    """
    `keys`, and the experiment's artifact keys that start with one of `key_prefixes`, as a `key` column.

    Those that start with a prefix are found among the experiment's keys (`_distinct_keys`), so that the index
    seeks each: a `LIKE` on the rows themselves reads every artifact of the experiment to find a few
    checkpoints among them.
    """
    if not key_prefixes:
        return _named_keys(keys, dialect)
    logged = _distinct_keys(artifacts, experiment_id)
    return (
        sa.select(logged.c.key)
        .where(
            logged.c.key.is_not(None),
            sa.or_(logged.c.key.in_(keys), *(_starts_with(logged.c.key, prefix) for prefix in key_prefixes)),
        )
        .subquery("logged")
    )


def _under(
    artifacts: sa.Table,
    experiment_id: models.ExperimentId,
    keys: frozenset[str],
    key_prefixes: frozenset[str],
    dialect: sa.Dialect,
) -> sa.ColumnElement[bool]:
    """Whether an artifact is under one of `keys`, or a key that starts with one of `key_prefixes` (`_keys_under`)."""
    if not key_prefixes:
        return artifacts.c.key.in_(keys)
    return artifacts.c.key.in_(sa.select(_keys_under(artifacts, experiment_id, keys, key_prefixes, dialect)))


def _starts_with(
    column: sa.ColumnElement[str], prefix: str | sa.ColumnElement[str]
) -> sa.ColumnElement[bool]:
    """Whether `column` starts with `prefix`, letter for letter: SQLite's `LIKE` takes `A` for `a`."""
    return sa.func.substr(column, 1, sa.func.length(prefix)) == prefix


def _named(
    rows: Collection[tuple[Any, ...]],
    columns: Sequence[tuple[str, type[sa.types.TypeEngine[Any]]]],
    name: str,
    dialect: sa.Dialect,
) -> sa.Subquery:
    """
    `rows` as a table of `columns`, to probe each by its index rather than hop through every value a table holds.

    A VALUES list, named by a WITH as SQLite cannot name the columns of one otherwise. Not a UNION ALL of a
    SELECT each, which Postgres plans one by one: 8 ms for the 200 metrics of a batch, every time one is
    logged.

    The values are written into the statement rather than bound, by the dialect's own escaping of a literal: thousands
    of them would pass the number of parameters one statement may bind (32,766 on some SQLite builds). And the
    statement is written as one text, not built as a SELECT object for each row, which took seconds to build and
    compile for 11,000 rows (0.7 s for the whole read now, and the same the first time). So a statement built on it
    must be executed `uncached` (see `_execute`), as its text is its cache key. What bounds it is the length of a statement
    (SQLite's default is 1,000,000 bytes: about 20,000 names of 30 characters).
    """
    if not rows:
        msg = f"cannot name no rows as table {name!r}: a VALUES list needs a row"
        raise ValueError(msg)
    # A driver that takes `%s` parameters has its dialect write a `%` in a literal twice, and so does `text` for the
    # whole statement: it is written once here, for `text` to do it.
    percent = "%" if dialect.paramstyle in {"format", "pyformat"} else "%%"
    escapes = [
        cast("Callable[[object], str]", sql_type().literal_processor(dialect=dialect))
        for _, sql_type in columns
    ]
    values = ", ".join(
        "("
        + ", ".join(escape(value).replace("%%", percent) for value, escape in zip(row, escapes, strict=True))
        + ")"
        for row in rows
    )
    statement = (
        f"WITH listed({', '.join(column for column, _ in columns)}) AS (VALUES {values}) SELECT * FROM listed"
    )
    # A `:` is how `text` marks a parameter of its own, and `\:` is how it is told there is none.
    text = statement.replace(":", "\\:")
    return (
        sa.text(text).columns(*(sa.column(column, sql_type()) for column, sql_type in columns)).subquery(name)
    )


def _named_keys(keys: frozenset[str], dialect: sa.Dialect) -> sa.Subquery:
    """`keys` as a `key` column, to probe each by its index rather than hop through every key a table holds."""
    return _named([(key,) for key in sorted(keys)], [("key", sa.String)], "logged", dialect)


def _grid_cells(first: int, last: int, grid: int) -> list[tuple[int, int]]:
    """
    The cells of a grid over the steps `first` to `last`: at most `grid` of them, as (after, up to and including).

    The cells run end to end, so every step is in exactly one, and the last ends on `last`. Their ends are every
    `stride`-th step from `first`, where `stride` is the smallest power of two that keeps them that few. A power of
    two, so a grid's cells stay put while a run trains, until its stride doubles.
    """
    stride = 1
    while True:
        ends = list(range(first, last + 1, stride))
        if ends[-1] != last:
            ends.append(last)
        if len(ends) <= grid:
            return list(itertools.pairwise([first - 1, *ends]))
        stride *= 2


def _logged_keys(table: sa.Table, runs: sa.Table, experiment_id: models.ExperimentId) -> sa.Subquery:
    """
    The keys a per-step `table` holds for a run of the experiment that is not soft-deleted, as a `key` column.

    The keys come from `_distinct_keys`; each is kept if any live run logged it, found by one probe per key that stops at
    the first such row (#372). The probe is scalar, with no order, so the index on the key and run answers it.
    """
    keys = _distinct_keys(table, experiment_id)
    # A key's first row in a live run, found through the run join: a key a live run logged costs one probe, and a key
    # only deleted runs logged reads only those runs' rows (#372). A scalar subquery, not an EXISTS, which Postgres
    # flattens into a join over every row.
    first_live_run = (
        sa.select(table.c.run_id)
        .select_from(table)
        .join(runs, table.c.run_id == runs.c.id)
        .where(
            table.c.experiment_id == experiment_id,
            table.c.key == keys.c.key,
            *_live_runs(runs, experiment_id),
        )
        .limit(1)  # any live run will do, so no order: an order walks the run index over every row (#372)
        .correlate(keys)
        .scalar_subquery()
    )
    logged_by_live_run = first_live_run.is_not(None)
    return sa.select(keys.c.key).where(keys.c.key.is_not(None), logged_by_live_run).subquery("logged_keys")


def _named_left_out(
    ends: Mapping[tuple[models.RunId, str], tuple[int, int]], left_out: Collection[tuple[models.RunId, str]]
) -> Iterator[MetricRow]:
    """What says that each series `left_out` was not read (`left_out_column`): a row at its first step, of its `ends`."""
    # The first step stays put while the run logs on.
    return (
        MetricRow(run_id, ends[run_id, key][0], models.left_out_column(key), 1.0, None)
        for run_id, key in left_out
    )


class SQLStoreBase[T](SQLTaskStore, ABC, models.DataStore[T]):
    """
    The full `DataStore` contract over a database SQLAlchemy has a dialect for. Tested on SQLite and Postgres only.

    A concrete store supplies only an `Engine` (connection handling, pooling, per-connection
    setup) and `_insert_ignoring_conflicts` -- the one statement SQLAlchemy spells per dialect.
    """

    def __init__(self, engine: sa.Engine, *, schema: str | None = None) -> None:
        """Declare every table on one `MetaData`, then bring the schema to the latest revision."""
        self._engine = engine
        self._metadata, self._tables = build_metadata(schema)

        with engine.connect() as conn:
            conn = conn.execution_options(**{SCHEMA_PREP_OPTION: True})
            with conn.begin():
                self._prepare_schema(conn)
                if schema is not None:
                    # Postgres-only: everything the baseline revision creates is unqualified (built
                    # with `schema=None`, see `migrations/env.py`), so which schema it lands in is
                    # whatever the connection's search_path resolves to for the rest of this transaction.
                    conn.execute(sa.text(f'SET search_path TO "{schema}"'))
                run_migrations(conn)
                self._verify_schema(conn)
                state = self._tables[AppState]
                conn.execute(
                    self._insert_ignoring_conflicts(state).values(
                        id=APP_STATE_ROW_ID, bootstrap_admin_assigned=False
                    )
                )

    @property
    def tables(self) -> Mapping[type[BaseModel], sa.Table]:
        """Every table this store manages, keyed by the pydantic model it stores."""
        return self._tables

    def dispose(self) -> None:
        """Close every connection this store's pool holds open (a later call just opens new ones)."""
        self._engine.dispose()

    @abstractmethod
    def _insert_ignoring_conflicts(self, table: sa.Table) -> sa.Insert:
        """
        An `INSERT` into `table` that silently skips a row violating a unique constraint or index.

        Every dialect spells this differently (`INSERT ... ON CONFLICT DO NOTHING` via its own
        `sqlalchemy.dialects.<name>.insert`), so it's the one statement each store supplies itself.
        """

    def _prepare_schema(self, conn: sa.Connection) -> None:
        """
        Run first in the schema creation/migration transaction `conn` is in.

        A no-op by default. A server-based database, where several worker processes can start
        against it at once, overrides this to take a lock that concurrent schema init then waits
        on (and to create anything the tables need to exist first, e.g. their schema).
        """

    def _verify_schema(self, conn: sa.Connection) -> None:
        """
        Run last in the schema creation/migration transaction `conn` is in, after `run_migrations`.

        A no-op by default. Overridden where a migration could commit with a less obvious integrity
        problem than the database's own constraints would catch -- see `SQLLiteStore`, whose batch
        migrations run with foreign key enforcement off.
        """

    @contextmanager
    def _begin(self, *, autocommit: bool = False) -> Generator[sa.Connection]:
        """
        A transaction on a connection of its own: committed once the block is done, rolled back if it raises.

        `Engine.begin()`, but with its commit in a span. A commit is a round trip (on Postgres, a wait for the WAL to
        reach disk) that the SQL instrumentation, which only sees statements, leaves out of every trace.

        `autocommit`, for a block whose every statement stands alone (a call that runs one): each is its own transaction
        where the database can (`_autocommit`), with no `BEGIN` or `COMMIT` to wait on. A block of several has to hold
        whatever is written between them, which SQLite, reading them all from one snapshot, never shows.
        """
        with self._engine.connect() as conn:
            alone = autocommit and self._autocommit(conn)
            with conn.begin() as transaction:
                yield conn
                if not alone:
                    with span("dlboard.store.commit", SpanKind.INTERNAL):
                        transaction.commit()

    def _autocommit(self, conn: sa.Connection) -> bool:
        """
        Make each statement on `conn`, not yet in a transaction, a transaction of its own, if the database can; whether it did.

        Not by default: SQLite's connections take their lock at a `BEGIN` of their own (see `SQLLiteStore`), and a round
        trip there is a function call.
        """
        del conn
        return False

    def _execute(self, statement: sa.Executable, *, uncached: bool = False) -> list[AnyRow]:
        """
        Run one statement in its own transaction, returning its rows (if it has any).

        `uncached` keeps the compiled statement out of the engine's cache, for one built on `_named`: its text, thousands
        of names long, is what the cache would be keyed by.
        """
        with self._begin(autocommit=True) as conn:
            if uncached:
                conn = conn.execution_options(compiled_cache=None)
            result = conn.execute(statement)
            return list(result.all()) if result.returns_rows else []

    def _fetch[RowT: BaseModel](
        self,
        model: type[RowT],
        statement: sa.Executable,
        *,
        no_validate: bool = False,
        uncached: bool = False,
    ) -> list[RowT]:
        """Run one statement in its own transaction, building a `model` from each row by column name."""
        with self._begin(autocommit=True) as conn:
            return [
                sql.construct(model, row, no_validate=no_validate)
                for row in conn.execute(statement, execution_options=_UNCACHED if uncached else {}).mappings()
            ]

    def _transaction(self, statements: Iterable[sa.Executable]) -> list[list[AnyRow]]:
        """
        Run several statements as one atomic transaction, returning each statement's rows.

        All-or-nothing: used for cascading soft-delete/restore/purge across multiple tables, where
        a failure partway through must not leave e.g. a project deleted but its experiments intact.
        """
        results: list[list[AnyRow]] = []
        with self._begin() as conn:
            for statement in statements:
                result = conn.execute(statement)
                results.append(list(result.all()) if result.returns_rows else [])
        return results

    def _insert_rows(self, model: type[BaseModel], rows: Iterable[BaseModel]) -> None:
        """Bulk-insert `rows` into `model`'s table in one transaction."""
        self._insert_into([(model, rows)])

    def _insert_into(
        self,
        tables: Iterable[tuple[type[BaseModel], Iterable[BaseModel]]],
        *,
        live_runs: Collection[models.RunId] = (),
    ) -> None:
        """
        Bulk-insert each table's rows, all in one transaction (one commit, however many tables).

        With `live_runs`, the runs the rows belong to are checked live in the same transaction, after the insert (a write
        first, as SQLite needs: `_ensure_runs_not_deleted`), so rows are never left logged to a run deleted meanwhile.
        """
        with span("dlboard.store.rows", SpanKind.INTERNAL):
            pending = [
                (self._tables[model], [sql.row_values(row, exclude=frozenset({sql.ID_KEY})) for row in rows])
                for model, rows in tables
            ]
        pending = [(table, values) for table, values in pending if values]
        if not pending:
            self._ensure_runs_not_deleted(set(live_runs))
            return
        with self._begin() as conn, span("dlboard.store.insert", SpanKind.INTERNAL):
            for table, values in pending:
                self._bulk_insert(conn, table, values)
            self._ensure_runs_not_deleted(set(live_runs), on=conn)

    def _bulk_insert(self, conn: sa.Connection, table: sa.Table, rows: list[dict[str, Any]]) -> None:
        """Insert `rows` (each keyed by column) into `table` on `conn`. A dialect may load them faster than this does."""
        conn.execute(sa.insert(table), rows)

    def _by_id[RowT: BaseModel](self, model: type[RowT], entity_id: int) -> list[RowT]:
        """`model`'s row with `entity_id`, if it exists and isn't soft-deleted."""
        table = self._tables[model]
        return self._fetch(
            model, sa.select(table).where(table.c.id == entity_id, table.c.deleted_at.is_(None))
        )

    def _fetch_deleted_at(self, model: type[BaseModel], entity_id: int) -> datetime | None:
        """Return a row's `deleted_at`, or raise if the row doesn't exist at all."""
        table = self._tables[model]
        rows = self._execute(sa.select(table.c.deleted_at).where(table.c.id == entity_id))
        if not rows:
            msg = f"{model.__name__} {entity_id} does not exist"
            raise models.EntityGoneError(msg)
        return rows[0][0]

    def _lock_live(self, conn: sa.Connection, model: type[BaseModel], entity_id: int) -> None:
        """
        Lock `model`'s row `entity_id` until `conn` commits, or raise `EntityGoneError` if it's missing or deleted.

        A write (that changes nothing) as the transaction's first statement, so what is looked up and created under the
        row is decided by one writer at a time, never by two that both found nothing. On SQLite it also takes the write
        lock up front: a read first could not wait for another writer's lock, and the write after it fails at once.
        """
        table = self._tables[model]
        locked = conn.execute(
            sa.update(table)
            .where(table.c.id == entity_id)
            .values(id=table.c.id)
            .returning(table.c.deleted_at)
        ).all()
        if not locked or locked[0][0] is not None:
            msg = f"{model.__name__} {entity_id} {'does not exist' if not locked else 'has been deleted'}"
            raise models.EntityGoneError(msg)

    def _ensure_not_deleted(self, model: type[BaseModel], entity_id: int) -> None:
        """Raise if `entity_id` doesn't exist, or has been soft-deleted."""
        if self._fetch_deleted_at(model, entity_id) is not None:
            msg = f"{model.__name__} {entity_id} has been deleted"
            raise models.EntityGoneError(msg)

    def _ensure_runs_not_deleted(
        self, run_ids: set[models.RunId], *, on: sa.Connection | None = None
    ) -> dict[models.RunId, models.ExperimentId]:
        """
        `_ensure_not_deleted` for many runs at once: one read, not one transaction a run (#436); the experiment of each.

        Raises as the one-at-a-time check does: for a run that does not exist, or that has been soft-deleted. `on` a
        transaction that has written what the runs are to own, the read shares their rows' lock (Postgres) until it
        commits, so a delete of one either waits for it or is seen here and rolls the write back: nothing is left logged
        to a run that is gone.
        """
        if not run_ids:
            return {}
        r = self._tables[models.Run]
        reads = (
            sa.select(r.c.id, r.c.experiment_id, r.c.deleted_at)
            .where(r.c.id.in_(batch))
            .with_for_update(read=True)
            for batch in _in_batches(run_ids)
        )
        found = {
            run_id: (experiment_id, deleted_at)
            for read in reads
            for run_id, experiment_id, deleted_at in (
                on.execute(read).all() if on is not None else self._execute(read)
            )
        }
        if missing := run_ids - found.keys():
            msg = f"Run {min(missing)} does not exist"
            raise models.EntityGoneError(msg)
        if deleted := {run_id for run_id, (_, deleted_at) in found.items() if deleted_at is not None}:
            msg = f"Run {min(deleted)} has been deleted"
            raise models.EntityGoneError(msg)
        return {run_id: experiment_id for run_id, (experiment_id, _) in found.items()}

    def _skip_flush(self, conn: sa.Connection) -> None:
        """
        Let the transaction `conn` is in commit without waiting for the disk, if the database can: see `_touch`.

        A no-op by default: SQLite has no such switch for one transaction.
        """

    def _touch(
        self,
        experiment_ids: Collection[models.ExperimentId],
        change: _Touch,
        *,
        seen: Collection[models.RunId] = (),
        wrote: Mapping[SeriesKind, _LastSteps] = MappingProxyType({}),
    ) -> None:
        """
        Move on each experiment's counter a live page polls for `change` (`_Touch`), and note the runs `seen` (`_seen`).

        A run that `wrote` behind what it had logged has that counted in the same transaction, so a page that
        finds the experiment changed finds the rewritten series changed too.

        One transaction, which does not wait for the disk to commit (`_skip_flush`), after the write's own commit, not
        folded into it: every write to an experiment moves its counter on, so the experiment's row would be locked for as
        long as the write took to commit. Both are self-healing (the next write moves the counter on and notes the run
        again), so what a crash between the two, or of the database before these reach the disk, can cost is a live page
        noticing one write late, never anything that was logged.
        """
        if not experiment_ids and not seen:
            return
        experiments = self._tables[models.Experiment]
        match change:
            case _Touch.ACTIVITY:
                values = {
                    experiments.c.revision: experiments.c.revision + 1,
                    experiments.c.last_activity_at: pendulum.now(pendulum.UTC),
                }
            case _Touch.VIEW:
                values = {experiments.c.revision: experiments.c.revision + 1}
            case _Touch.NOTES:
                values = {experiments.c.notes_revision: experiments.c.notes_revision + 1}
        with self._begin() as conn:
            self._skip_flush(conn)
            if experiment_ids:
                conn.execute(
                    sa.update(experiments).where(experiments.c.id.in_(set(experiment_ids))).values(values)
                )
            # Built on `_named` when anything was logged, so kept out of the statement cache: see `_execute`.
            uncached: dict[str, Any] = {"compiled_cache": None} if any(wrote.values()) else {}
            for note in self._seen(seen, wrote) if seen else ():
                conn.execute(note, execution_options=uncached)

    def get_project_stats(self) -> dict[models.ProjectId, models.ProjectStats]:
        """Every (non-deleted) project's activity; a project with no experiments is simply absent."""
        p, e, r = (self._tables[m] for m in (models.Project, models.Experiment, models.Run))
        rows = self._execute(
            sa.select(
                p.c.id,
                sa.func.count(sa.distinct(e.c.id)),
                sa.func.count(r.c.id),
                sa.func.max(e.c.last_activity_at),
            )
            .select_from(
                p.join(e, sa.and_(e.c.project_id == p.c.id, e.c.deleted_at.is_(None))).outerjoin(
                    r, sa.and_(r.c.experiment_id == e.c.id, r.c.deleted_at.is_(None))
                )
            )
            .where(p.c.deleted_at.is_(None))
            .group_by(p.c.id)
        )
        return {
            project_id: models.ProjectStats(
                experiment_count=experiments, run_count=runs, last_activity_at=last_activity
            )
            for project_id, experiments, runs, last_activity in rows
        }

    def get_experiment_stats(
        self, project_id: models.ProjectId, experiment_ids: Collection[models.ExperimentId] | None = None
    ) -> dict[models.ExperimentId, models.ActivityStats]:
        """
        Each of a project's (non-deleted) experiments' activity, keyed by experiment id: of `experiment_ids`, if given.

        Each experiment's runs are counted on their own (a seek of its live runs), not joined and grouped: a join reads
        every run of the project, whichever experiments are asked for.
        """
        p, e, r = (self._tables[m] for m in (models.Project, models.Experiment, models.Run))
        run_count = (
            sa.select(sa.func.count())
            .select_from(r)
            .where(r.c.experiment_id == e.c.id, r.c.deleted_at.is_(None))
            .scalar_subquery()
        )
        rows = self._execute(
            sa.select(e.c.id, run_count, e.c.last_activity_at)
            .select_from(e.join(p, p.c.id == e.c.project_id))
            .where(
                e.c.project_id == project_id,
                e.c.deleted_at.is_(None),
                p.c.deleted_at.is_(None),
                *([e.c.id.in_(experiment_ids)] if experiment_ids is not None else []),
            )
        )
        return {
            experiment_id: models.ActivityStats(run_count=runs, last_activity_at=last_activity)
            for experiment_id, runs, last_activity in rows
        }

    def get_or_create_user(self, principal: models.Principal) -> models.User:
        """
        Get the user for `principal`'s `(issuer, subject)`, creating it if this is the first time it's been seen.

        A brand new user is granted no scopes. The exception is the very first unverified user any
        store instance ever creates (see `models.UNVERIFIED_ISSUER`): it atomically claims a one-time
        "bootstrap admin" grant (`Scope.ALL`), via `AppState.bootstrap_admin_assigned`, so a single
        local user gets full permissions with zero configuration. Every user after that gets
        nothing, so this never silently generalizes into "everyone who connects is admin" if the
        same database ends up shared by more than one person. A verified identity never claims it at
        all: on a deployment that actually authenticates people, "whoever signs in first" is not an
        acceptable way to pick an admin (see `AuthSettings.admin_users` instead).
        """
        users = self._tables[models.User]
        by_identity = sa.select(users).where(
            users.c.issuer == principal.issuer, users.c.subject == principal.subject
        )
        if existing := self._fetch(models.User, by_identity):
            return self._refresh_user(existing[0], principal)

        self._execute(
            self._insert_ignoring_conflicts(users).values(
                sql.row_values(models.NewUser.from_principal(principal))
            )
        )
        created = self._fetch(models.User, by_identity)
        if not created:
            msg = f"The username {principal.username!r} is already another account's"
            raise models.UsernameTakenError(msg)
        (user,) = created
        if principal.issuer != models.UNVERIFIED_ISSUER:
            return user

        # A single conditional `UPDATE` is atomic under concurrent writers: if two processes race
        # this for the first time simultaneously, only one can ever see (and flip) the flag unset. The grant is in
        # the same transaction, so a failure between the two cannot spend the claim on nobody.
        state = self._tables[AppState]
        with self._begin() as conn:
            claimed = conn.execute(
                sa.update(state)
                .where(state.c.id == APP_STATE_ROW_ID, sa.not_(state.c.bootstrap_admin_assigned))
                .values(bootstrap_admin_assigned=True)
                .returning(state.c.id)
            ).all()
            if not claimed:
                return user
            _log.info("Granting bootstrap admin scopes to user %s (%s)", user.id, user.username)
            granted = conn.execute(sql.update(users, user.model_copy(update={"scopes": [models.Scope.ALL]})))
            return sql.construct(models.User, granted.mappings().one())

    def _refresh_user(self, user: models.User, principal: models.Principal) -> models.User:
        """`user`, with whatever its issuer now says about its email/groups written back if it changed."""
        groups = sorted(principal.groups)
        if (user.email, user.groups) == (principal.email, groups):
            return user
        return self.update_user(user.model_copy(update={"email": principal.email, "groups": groups}))

    def get_user(self, user_id: models.UserId) -> models.User | None:
        """A user by id."""
        users = self._tables[models.User]
        return next(iter(self._fetch(models.User, sa.select(users).where(users.c.id == user_id))), None)

    def find_user(self, username: str) -> models.User | None:
        """A user by their (unique) username."""
        users = self._tables[models.User]
        return next(
            iter(self._fetch(models.User, sa.select(users).where(users.c.username == username))), None
        )

    def update_user(self, user: models.User) -> models.User:
        """
        Update a user, e.g. to grant/revoke scopes.

        Its `session_epoch` only ever goes up: one read before a "sign out everywhere" (a password change, say) and
        written back after it must not sign those sessions back in.
        """
        _log.debug("updating user %s", user.id)
        users = self._tables[models.User]
        epoch = sa.case(
            (users.c.session_epoch > user.session_epoch, users.c.session_epoch), else_=user.session_epoch
        )
        (updated,) = self._fetch(models.User, sql.update(users, user).values(session_epoch=epoch))
        return updated

    def list_project_grants(
        self, project_ids: Collection[models.ProjectId], *, user_ids: Collection[models.UserId] | None = None
    ) -> list[models.ProjectGrant]:
        """Every grant on any of `project_ids` (only those naming one of `user_ids`, if given)."""
        grants = self._tables[models.ProjectGrant]
        where = [grants.c.project_id.in_(project_ids)]
        if user_ids is not None:
            where.append(grants.c.user_id.in_(user_ids))
        return self._fetch(models.ProjectGrant, sa.select(grants).where(*where).order_by(grants.c.id))

    def grants_for(self, user: models.User) -> list[models.ProjectGrant]:
        """Every grant naming `user` directly, or one of `user.groups`."""
        grants = self._tables[models.ProjectGrant]
        return self._fetch(
            models.ProjectGrant,
            sa.select(grants).where(sa.or_(grants.c.user_id == user.id, grants.c.group.in_(user.groups))),
        )

    def set_project_grant(self, grant: models.NewProjectGrant) -> models.ProjectGrant:
        """Grant a role on a project, replacing whatever that same user/group already had there."""
        grants = self._tables[models.ProjectGrant]
        grantee = (
            grants.c.user_id == grant.user_id if grant.user_id is not None else grants.c.group == grant.group
        )
        replace = sa.delete(grants).where(grants.c.project_id == grant.project_id, grantee)
        self._transaction([replace, sql.insert(grants, grant)])
        (stored,) = self._fetch(
            models.ProjectGrant, sa.select(grants).where(grants.c.project_id == grant.project_id, grantee)
        )
        return stored

    def delete_project_grant(self, project_id: models.ProjectId, grant_id: int) -> None:
        """Remove one of `project_id`'s grants."""
        grants = self._tables[models.ProjectGrant]
        self._execute(sa.delete(grants).where(grants.c.id == grant_id, grants.c.project_id == project_id))

    def set_project_invite(self, invite: models.NewProjectInvite) -> models.ProjectInvite:
        """Invite an email to a project: replaces the project's earlier invite of the same address."""
        invites = self._tables[models.ProjectInvite]
        same = (invites.c.project_id == invite.project_id, invites.c.email == invite.email)
        self._transaction([sa.delete(invites).where(*same), sql.insert(invites, invite)])
        (stored,) = self._fetch(models.ProjectInvite, sa.select(invites).where(*same))
        return stored

    def list_project_invites(self, project_ids: Collection[models.ProjectId]) -> list[models.ProjectInvite]:
        """The invites still waiting on `project_ids`, expired ones included."""
        invites = self._tables[models.ProjectInvite]
        return self._fetch(
            models.ProjectInvite,
            sa.select(invites).where(invites.c.project_id.in_(project_ids)).order_by(invites.c.id),
        )

    def delete_project_invite(self, project_id: models.ProjectId, invite_id: int) -> None:
        """Withdraw one of `project_id`'s invites."""
        invites = self._tables[models.ProjectInvite]
        self._execute(sa.delete(invites).where(invites.c.id == invite_id, invites.c.project_id == project_id))

    def take_project_invites(self, email: str, now: datetime) -> list[models.ProjectInvite]:
        """Every invite to `email` (any case) that hasn't expired by `now`: all of them are gone after, expired ones too."""
        invites = self._tables[models.ProjectInvite]
        taken = self._fetch(
            models.ProjectInvite,
            sa.delete(invites).where(invites.c.email == email.lower()).returning(invites),
        )
        return [invite for invite in taken if invite.expires_at > now]

    def create_api_token(self, token: models.NewApiToken) -> models.ApiToken:
        """Store a freshly minted API token's hash."""
        (created,) = self._fetch(models.ApiToken, sql.insert(self._tables[models.ApiToken], token))
        return created

    def get_api_token(self, token_id: str) -> models.HeldApiToken | None:
        """An API token by its public `token_id`, revoked or not, with its user: one statement, as every request asks."""
        tokens, users = self._tables[models.ApiToken], self._tables[models.User]
        with self._begin(autocommit=True) as conn:
            row = (
                conn.execute(
                    sa.select(*sql.prefixed(tokens, "token_"), *sql.prefixed(users, "user_"))
                    .join(users, users.c.id == tokens.c.user_id)
                    .where(tokens.c.token_id == token_id)
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            return None
        return models.HeldApiToken(
            sql.construct(models.ApiToken, row, prefix="token_"),
            sql.construct(models.User, row, prefix="user_"),
        )

    def list_api_tokens(self, user_id: models.UserId) -> list[models.ApiToken]:
        """`user_id`'s full API tokens, newest first, including revoked ones: not the run tokens a job carries."""
        tokens = self._tables[models.ApiToken]
        return self._fetch(
            models.ApiToken,
            sa.select(tokens)
            .where(tokens.c.user_id == user_id, tokens.c.run_id.is_(None))
            .order_by(tokens.c.id.desc()),
        )

    def revoke_api_token(self, api_token_id: int, user_id: models.UserId) -> None:
        """Revoke one of `user_id`'s API tokens; anyone else's is left alone."""
        tokens = self._tables[models.ApiToken]
        self._execute(
            sa.update(tokens)
            .where(tokens.c.id == api_token_id, tokens.c.user_id == user_id, tokens.c.revoked_at.is_(None))
            .values(revoked_at=pendulum.now(pendulum.UTC))
        )

    def touch_api_token(self, api_token_id: int) -> None:
        """Record that an API token was just used."""
        tokens = self._tables[models.ApiToken]
        self._execute(
            sa.update(tokens)
            .where(tokens.c.id == api_token_id)
            .values(last_used_at=pendulum.now(pendulum.UTC))
        )

    def get_password_credential(self, user_id: models.UserId) -> models.PasswordCredential | None:
        """`user_id`'s password hash, if they have one."""
        creds = self._tables[models.PasswordCredential]
        return next(
            iter(self._fetch(models.PasswordCredential, sa.select(creds).where(creds.c.user_id == user_id))),
            None,
        )

    def set_password_credential(self, credential: models.PasswordCredential) -> None:
        """Set (or replace) a user's password hash."""
        creds = self._tables[models.PasswordCredential]
        self._transaction(
            [
                sa.delete(creds).where(creds.c.user_id == credential.user_id),
                sql.insert(creds, credential.model_copy(update={"id": None})),
            ]
        )

    def add_password_credential(self, credential: models.PasswordCredential) -> bool:
        """Give a user a password hash only if they have none: whether this did (one statement, so of two at once one does)."""
        creds = self._tables[models.PasswordCredential]
        added = self._execute(
            self._insert_ignoring_conflicts(creds)
            .values(credential.model_dump(mode="json", exclude={"id"}))
            .returning(creds.c.id)
        )
        return bool(added)

    def set_refresh_credential(self, credential: models.RefreshCredential) -> None:
        """Set (or replace) a user's encrypted refresh token."""
        creds = self._tables[models.RefreshCredential]
        self._transaction(
            [
                sa.delete(creds).where(creds.c.user_id == credential.user_id),
                sql.insert(creds, credential.model_copy(update={"id": None})),
            ]
        )

    def delete_refresh_credential(self, user_id: models.UserId) -> None:
        """Forget a user's refresh token, if they have one."""
        creds = self._tables[models.RefreshCredential]
        self._execute(sa.delete(creds).where(creds.c.user_id == user_id))

    def refresh_credentials_due(
        self, checked_before: datetime, *, limit: int
    ) -> list[models.RefreshCredential]:
        """Up to `limit` refresh tokens last renewed before `checked_before`, the longest unchecked first."""
        creds = self._tables[models.RefreshCredential]
        return list(
            self._fetch(
                models.RefreshCredential,
                sa.select(creds)
                .where(creds.c.checked_at < checked_before)
                .order_by(creds.c.checked_at, creds.c.id)
                .limit(limit),
            )
        )

    def create_project(
        self, project: models.NewProject, *, owner_id: models.UserId | None = None
    ) -> models.Project:
        """Create a new project, and its `OWNER` grant to `owner_id` (if given) in the same transaction."""
        _log.debug("Creating project with name %s", project.name)
        with self._begin() as conn:
            return self._create_project_on(conn, project, owner_id)

    def get_or_create_owned_project(
        self, project: models.NewProject, owner_id: models.UserId
    ) -> models.Project:
        """
        The live project named `project.name` that `owner_id` created, else `project`, created now and owned by them.

        The owner's row is locked first (a write that changes nothing), so their requests that race to create one name
        do it one at a time, and the later finds the earlier's.
        """
        projects, users = self._tables[models.Project], self._tables[models.User]
        with self._begin() as conn:
            conn.execute(sa.update(users).where(users.c.id == owner_id).values(id=users.c.id))
            if (
                existing := conn.execute(
                    sa.select(projects)
                    .where(
                        projects.c.name == project.name,
                        projects.c.created_by == owner_id,
                        projects.c.deleted_at.is_(None),
                    )
                    .order_by(projects.c.id)
                    .limit(1)
                )
                .mappings()
                .first()
            ):
                return sql.construct(models.Project, existing)
            return self._create_project_on(
                conn, project.model_copy(update={"created_by": owner_id}), owner_id
            )

    def _create_project_on(
        self, conn: sa.Connection, project: models.NewProject, owner_id: models.UserId | None
    ) -> models.Project:
        created = sql.construct(
            models.Project, conn.execute(sql.insert(self._tables[models.Project], project)).mappings().one()
        )
        if owner_id is not None:
            grant = models.NewProjectGrant(
                project_id=created.id, user_id=owner_id, role=models.ProjectRole.OWNER
            )
            conn.execute(sql.insert(self._tables[models.ProjectGrant], grant))
        return created

    def get_or_create_project(
        self, name: str, description: str = "", created_by: models.UserId | None = None
    ) -> models.Project:
        """Get the project named `name`, creating it (with `description`) if it doesn't exist yet."""
        projects = self._tables[models.Project]
        existing = self._fetch(
            models.Project,
            sa.select(projects).where(projects.c.name == name, projects.c.deleted_at.is_(None)),
        )
        if existing:
            return existing[0]
        return self.create_project(
            models.NewProject(name=name, description=description, created_by=created_by)
        )

    def get_project(self, database_id: models.ProjectId) -> models.Project | None:
        """A (non-deleted) project by id, or `None` if it doesn't exist (or has been deleted)."""
        _log.debug("getting project %s", database_id)
        return next(iter(self._by_id(models.Project, database_id)), None)

    def get_projects(self) -> Iterator[models.Project]:
        """Get all (non-deleted) projects."""
        _log.debug("getting projects")
        projects = self._tables[models.Project]
        yield from self._fetch(models.Project, sa.select(projects).where(projects.c.deleted_at.is_(None)))

    def update_project(self, project: models.Project) -> models.Project:
        """Update a project."""
        _log.debug("updating project %s", project.id)
        (updated,) = self._fetch(models.Project, sql.update(self._tables[models.Project], project))
        return updated

    def create_experiment(self, experiment: models.NewExperiment) -> models.Experiment:
        """Create a new experiment."""
        _log.info("Creating experiment for project %s", experiment.project_id)
        self._ensure_not_deleted(models.Project, experiment.project_id)
        (created,) = self._fetch(models.Experiment, sql.insert(self._tables[models.Experiment], experiment))
        return created

    def get_or_create_experiment(
        self,
        project_id: models.ProjectId,
        name: str = "default",
        created_by: models.UserId | None = None,
        source: models.ExperimentSource | None = None,
    ) -> models.Experiment:
        """
        Get the named experiment within `project_id`, creating it if it doesn't exist yet.

        One at a time per project (`_lock_live`): the workers of a sweep that all start at once get one experiment,
        not one each.
        """
        experiments = self._tables[models.Experiment]
        named = (
            sa.select(experiments)
            .where(
                experiments.c.project_id == project_id,
                experiments.c.name == name,
                experiments.c.deleted_at.is_(None),
            )
            .order_by(experiments.c.id)
            .limit(1)
        )
        with self._begin() as conn:
            self._lock_live(conn, models.Project, project_id)
            row = (
                conn.execute(named).mappings().first()
                or conn.execute(
                    sql.insert(
                        experiments,
                        models.NewExperiment(
                            project_id=project_id, name=name, created_by=created_by, source=source
                        ),
                    )
                )
                .mappings()
                .one()
            )
            return sql.construct(models.Experiment, row)

    def get_experiment(self, database_id: int) -> models.Experiment | None:
        """Get an experiment by id, or None if it doesn't exist (or has been deleted)."""
        _log.debug("Getting experiment id %s", database_id)
        return next(iter(self._by_id(models.Experiment, database_id)), None)

    def get_experiments(self, project_id: models.ProjectId) -> Iterator[models.Experiment]:
        """Get all (non-deleted) experiments belonging to a project."""
        _log.debug("Get experiments for project %s", project_id)
        experiments = self._tables[models.Experiment]
        return iter(
            self._fetch(
                models.Experiment,
                sa.select(experiments).where(
                    experiments.c.project_id == project_id, experiments.c.deleted_at.is_(None)
                ),
            )
        )

    def search_experiments(
        self,
        project_id: models.ProjectId,
        *,
        name_contains: str = "",
        limit: int = 24,
        offset: int = 0,
        before: tuple[datetime, int] | None = None,
    ) -> models.ExperimentList:
        """
        A page of a project's (non-deleted) experiments whose name or id matches, the newest first, and how many did.

        Sought by `idx_Experiment_project (project_id, created_at)`, from `before` when it is given (`_earlier`).
        """
        experiments = self._tables[models.Experiment]
        matching = [
            experiments.c.project_id == project_id,
            experiments.c.deleted_at.is_(None),
            *_name_matches(experiments, name_contains),
        ]
        ((total,),) = self._execute(sa.select(sa.func.count()).select_from(experiments).where(*matching))
        page = self._fetch(
            models.Experiment,
            sa.select(experiments)
            .where(*matching, *([] if before is None else [_earlier(experiments, *before)]))
            .order_by(experiments.c.created_at.desc(), experiments.c.id.desc())
            .limit(limit)
            .offset(offset),
        )
        return models.ExperimentList(total=total, experiments=page)

    def search_experiments_in(
        self, project_ids: Collection[models.ProjectId], *, name_contains: str, limit: int
    ) -> list[models.Experiment]:
        """The newest `limit` (non-deleted) experiments of any of `project_ids` whose name or id matches."""
        if not project_ids:
            return []
        experiments = self._tables[models.Experiment]
        return self._fetch(
            models.Experiment,
            sa.select(experiments)
            .where(
                experiments.c.project_id.in_(sorted(project_ids)),
                experiments.c.deleted_at.is_(None),
                *_name_matches(experiments, name_contains),
            )
            .order_by(experiments.c.created_at.desc(), experiments.c.id.desc())
            .limit(limit),
        )

    def get_experiments_by_id(
        self, experiment_ids: Collection[models.ExperimentId]
    ) -> list[models.Experiment]:
        """The (non-deleted) experiments of `experiment_ids` that exist."""
        if not experiment_ids:
            return []
        experiments = self._tables[models.Experiment]
        return self._fetch(
            models.Experiment,
            sa.select(experiments).where(
                experiments.c.id.in_(sorted(experiment_ids)), experiments.c.deleted_at.is_(None)
            ),
        )

    def update_experiment(self, experiment: models.Experiment) -> models.Experiment:
        """Update an experiment."""
        _log.debug("updating experiment %s", experiment.id)
        (updated,) = self._fetch(models.Experiment, sql.update(self._tables[models.Experiment], experiment))
        return updated

    def create_run(self, run: models.NewRun) -> models.Run:
        self._ensure_not_deleted(models.Experiment, run.experiment_id)
        (created,) = self._fetch(models.Run, sql.insert(self._tables[models.Run], run))
        self._touch({run.experiment_id}, _Touch.ACTIVITY)
        return created

    def get_run(self, run_id: models.RunId) -> models.Run | None:
        """A (non-deleted) run by id."""
        return next(iter(self._by_id(models.Run, run_id)), None)

    def finish_run(self, run_id: models.RunId, status: models.RunStatus, ended_at: datetime) -> models.Run:
        """
        Record that a run is done: its `status` and when it `ended_at`. Raises if it is missing or deleted.

        `done_at` moves to now only if the status is one the run didn't have: a run reporting the same end again (Lightning
        finalizes after `fit` and after `test`) ended once. A new end is queued for run-end work in the same transaction.
        """
        self._ensure_not_deleted(models.Run, run_id)
        runs = self._tables[models.Run]
        changed = sa.or_(runs.c.done_at.is_(None), runs.c.status.is_distinct_from(status.value))
        now = pendulum.now(pendulum.UTC)
        with self._begin() as conn:
            row = (
                conn.execute(
                    sa.update(runs)
                    .where(runs.c.id == run_id)
                    .values(
                        status=status.value,
                        ended_at=ended_at,
                        done_at=sa.case(
                            (changed, sa.literal(now, runs.c.done_at.type)), else_=runs.c.done_at
                        ),
                    )
                    .returning(runs)
                )
                .mappings()
                .one()
            )
            finished = sql.construct(models.Run, row)
            if finished.done_at == now:  # this end is new: the old one stays as it was
                self._queue_run_ends(conn, [RunEnded(run_id=run_id, done_at=now)])
        self._touch({finished.experiment_id}, _Touch.ACTIVITY)
        return finished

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
        """
        A page (`limit` of `None` being every one) of an experiment's (non-deleted) runs, most recently created first.

        Only `run_ids`, if given, those `name_contains` finds, those with any of `tags`, those older than `created_before` or
        listed after `before`, and not the kept ones unless `include_kept`. Served by `idx_Run_live (experiment_id,
        created_at)` from either end (or from `before`), a tag's runs by `idx_RunTag_tag`.
        """
        runs = self._tables[models.Run]
        newest_first = (runs.c.created_at.desc(), runs.c.id.desc())
        return iter(
            self._fetch(
                models.Run,
                sa.select(runs)
                .where(
                    runs.c.experiment_id == experiment_id,
                    runs.c.deleted_at.is_(None),
                    *_runs_among(runs.c.id, run_ids),
                    *_name_matches(runs, name_contains),
                    *self._tagged(runs, experiment_id, tags),
                    *([] if created_before is None else [runs.c.created_at < created_before]),
                    *([] if before is None else [_earlier(runs, *before)]),
                    *([] if include_kept else [runs.c.kept_at.is_(None)]),
                )
                .order_by(*((runs.c.created_at, runs.c.id) if oldest_first else newest_first))
                .limit(limit)
                .offset(offset),
            )
        )

    def _tagged(
        self, runs: sa.Table, experiment_id: models.ExperimentId, tags: frozenset[str]
    ) -> list[sa.ColumnElement[bool]]:
        """
        What keeps the runs of the experiment with any of `tags` (normalized); nothing, for no tags.

        The tags are found by the unique `(project_id, name)` in the experiment's project, and their runs by `idx_RunTag_tag`.
        """
        if not tags:
            return []
        exp_table, tag_table, run_tags = (
            self._tables[m] for m in (models.Experiment, models.Tag, models.RunTag)
        )
        project = sa.select(exp_table.c.project_id).where(exp_table.c.id == experiment_id).scalar_subquery()
        tagged = (
            sa.select(run_tags.c.run_id)
            .join(tag_table, tag_table.c.id == run_tags.c.tag_id)
            .where(
                tag_table.c.project_id == project,
                tag_table.c.name.in_({models.normalize_tag(tag) for tag in tags}),
                run_tags.c.experiment_id == experiment_id,
            )
        )
        return [runs.c.id.in_(tagged)]

    def count_runs(
        self,
        experiment_id: models.ExperimentId,
        *,
        before: tuple[datetime, int] | None = None,
        include_kept: bool = True,
        spare_running_after: datetime | None = None,
        limit: int,
    ) -> int:
        """
        How many of an experiment's (non-deleted) runs match, up to `limit`: counted by the database, none of them read.

        Those before `before` (a `(created_at, id)`, the order `get_runs` lists in), not the kept ones unless
        `include_kept`, and not a run still running that was created after `spare_running_after`. The count stops at
        `limit`, so what a backlog costs is what the caller says it will count to.
        """
        runs = self._tables[models.Run]
        counted = (
            sa.select(sa.literal(1))
            .select_from(runs)
            .where(
                runs.c.experiment_id == experiment_id,
                runs.c.deleted_at.is_(None),
                *([] if before is None else [_earlier(runs, *before)]),
                *([] if include_kept else [runs.c.kept_at.is_(None)]),
                *(
                    []
                    if spare_running_after is None
                    else [
                        sa.not_(
                            sa.and_(
                                runs.c.status == models.RunStatus.RUNNING,
                                runs.c.created_at > spare_running_after,
                            )
                        )
                    ]
                ),
            )
            .limit(limit)
            .subquery()
        )
        ((count,),) = self._execute(sa.select(sa.func.count()).select_from(counted))
        return count

    def log_metrics(self, metric: Iterable[models.LoggedMetrics]) -> None:
        """Log a batch of metrics to the data store."""
        _log.debug("Logging metrics batch")
        with span("dlboard.metrics.parse", SpanKind.INTERNAL):
            metric = list(metric)
        self._insert_into(
            [
                (
                    models.UnderlyingMetricTableEntry,
                    itertools.chain.from_iterable(m.to_underlying() for m in metric),
                ),
                (
                    models.UnderlyingHistogramTableEntry,
                    itertools.chain.from_iterable(m.to_underlying_histograms() for m in metric),
                ),
            ],
            live_runs={m.run_id for m in metric},
        )
        self._touch(
            {m.experiment_id for m in metric},
            _Touch.ACTIVITY,
            seen={m.run_id for m in metric},
            wrote={
                SeriesKind.METRICS: _last_steps(
                    ((m.run_id, m.experiment_id, key), m.step) for m in metric for key in m.metrics
                ),
                SeriesKind.HISTOGRAMS: _last_steps(
                    ((m.run_id, m.experiment_id, key), m.step) for m in metric for key in m.histograms
                ),
            },
        )

    def _seen(
        self, run_ids: Collection[models.RunId], wrote: Mapping[SeriesKind, _LastSteps]
    ) -> Iterator[sa.Update]:
        """
        Note that `run_ids` were heard from now: their `last_seen_at`, and a run that was given up as lost runs again.

        At most once every `_SEEN_EVERY` a run (a lost run at once): its batches arrive every few seconds, and a write
        each would be a write per batch more on `Run`. Run by `_touch`, and self-healing as it is: the next batch notes the
        run again.

        A run that `wrote` behind what it had logged already has that counted with it (`Run.rewrites`), in the
        same statement, so that a batch waits on no other. More than one only for a batch of more than
        `_IN_BATCH` series, or of more than one kind.
        """
        runs, now = self._tables[models.Run], pendulum.now(pendulum.UTC)
        lost = runs.c.lost_at.is_not(None)
        behind = [
            self._went_back(kind, [(*series, step) for series, step in batch])
            for kind, last in wrote.items()
            for batch in itertools.batched(last.items(), _IN_BATCH)
        ]
        for went_back in behind or [sa.false()]:
            yield (
                sa.update(runs)
                .where(
                    runs.c.id.in_(set(run_ids)),
                    sa.or_(
                        runs.c.last_seen_at.is_(None),
                        runs.c.last_seen_at < now - _SEEN_EVERY,
                        lost,
                        went_back,
                    ),
                )
                .values(
                    last_seen_at=now,
                    status=sa.case((lost, models.RunStatus.RUNNING.value), else_=runs.c.status),
                    ended_at=sa.case((lost, sa.null()), else_=runs.c.ended_at),
                    done_at=sa.case((lost, sa.null()), else_=runs.c.done_at),
                    lost_at=None,
                    rewrites=runs.c.rewrites + sa.case((went_back, 1), else_=0),
                )
            )

    def _went_back(
        self, kind: SeriesKind, written: Sequence[tuple[models.RunId, models.ExperimentId, str, int]]
    ) -> sa.ColumnElement[bool]:
        """
        Whether a run (of the statement this is put in) has a later step of a series than the last just `written` of it.

        Each of `written` is a run, its experiment, a key and the last step of it in a batch. A batch that
        holds a series' last step is its newest write, which `series_marks` tells it by, so only one that ends
        behind it counts. Asked once the batch is committed, so of two of one run written at once, whichever
        commits last sees the other.
        """
        m, runs = self._of_kind(kind), self._tables[models.Run]
        columns = [
            ("run_id", sa.Integer),
            ("experiment_id", sa.Integer),
            ("key", sa.String),
            ("step", sa.Integer),
        ]
        batch = _named(written, columns, "written", self._engine.dialect)
        later = sa.exists().where(
            m.c.experiment_id == batch.c.experiment_id,
            m.c.key == batch.c.key,
            m.c.run_id == batch.c.run_id,
            m.c.step > batch.c.step,
        )
        return runs.c.id.in_(sa.select(batch.c.run_id).where(later))

    def heartbeat(self, run_id: models.RunId) -> None:
        """A run's client says it is alive, between batches (a long evaluation): as `_seen`."""
        self._touch((), _Touch.ACTIVITY, seen={run_id})

    def mark_lost_runs(self, quiet_since: datetime, *, limit: int) -> int:
        """
        Give up as lost at most `limit` live runs still `RUNNING` but not heard from since `quiet_since`; how many.

        A run never heard from (from before `last_seen_at`, or a client that died as it started) counts from when it was
        created. Each is marked `UNKNOWN`, ended when it was last seen, and `lost_at` now. Found by `idx_Run_running`.
        """
        runs = self._tables[models.Run]
        quiet = sa.or_(
            runs.c.last_seen_at < quiet_since,
            sa.and_(runs.c.last_seen_at.is_(None), runs.c.created_at < quiet_since),
        )
        due = (
            sa.select(runs.c.id)
            .where(runs.c.status == models.RunStatus.RUNNING.value, runs.c.deleted_at.is_(None), quiet)
            .limit(limit)
            .scalar_subquery()
        )
        now = pendulum.now(pendulum.UTC)
        with self._begin() as conn:
            marked = conn.execute(
                sa.update(runs)
                .where(runs.c.id.in_(due))
                .values(
                    status=models.RunStatus.UNKNOWN.value,
                    ended_at=sa.func.coalesce(runs.c.last_seen_at, runs.c.created_at),
                    lost_at=now,
                    done_at=now,
                )
                .returning(runs.c.id, runs.c.experiment_id)
            ).all()
            # Each one's end, queued with it: a lost run ends as surely as a finished one.
            self._queue_run_ends(conn, (RunEnded(run_id=run_id, done_at=now) for run_id, _ in marked))
        self._touch({experiment_id for _, experiment_id in marked}, _Touch.ACTIVITY)
        return len(marked)

    def fetch_metrics(
        self,
        experiment_id: models.ExperimentId,
        *,
        keys: frozenset[str] | None = None,
        run_ids: frozenset[models.RunId] | None,
        reduction: models.MetricReduction = models.MetricReduction.HISTORY,
    ) -> MetricFrame:
        """
        An experiment's (non-deleted runs') metrics -- only `keys`, if given, else every metric.

        Every step, unless a `reduction` asks for less: then a row per run and key, found without reading the rest.
        """
        match reduction:
            # `fetch_metric_slices` is what slices.
            case models.MetricReduction.HISTORY | models.MetricReduction.SLICED:
                rows = self._execute(self._metric_history(experiment_id, keys, run_ids))
            case models.MetricReduction.NEWEST_RUNS:
                rows = self._newest_runs(experiment_id, keys, run_ids)
            case models.MetricReduction.LATEST:
                rows = self._metric_ends(experiment_id, keys, run_ids, latest=True)
            case models.MetricReduction.FIRST:
                rows = self._metric_ends(experiment_id, keys, run_ids, latest=False)
            case models.MetricReduction.MIN:
                rows = self._metric_summaries(experiment_id, keys, run_ids, sa.func.min)
            case models.MetricReduction.MAX:
                rows = self._metric_summaries(experiment_id, keys, run_ids, sa.func.max)
            case models.MetricReduction.MEAN:
                rows = self._metric_summaries(experiment_id, keys, run_ids, sa.func.avg)
        return MetricFrame.from_rows(rows)

    def _metric_history(
        self,
        experiment_id: models.ExperimentId,
        keys: frozenset[str] | None,
        run_ids: frozenset[models.RunId] | None,
    ) -> sa.Select[*tuple[Any, ...]]:
        """What reads every row of the live runs' series of `keys` (every key, if `None`), in the order they were written."""
        # `UnderlyingMetricTableEntry` has no `deleted_at` of its own -- visibility is inherited
        # transitively through its run, which is always soft-deleted in the same cascade as its
        # metrics' logical owner (see `_mark_deleted`), so a join against `Run` is sufficient.
        m, r = self._tables[models.UnderlyingMetricTableEntry], self._tables[models.Run]
        key_filter = _among_keys(m.c.key, keys)
        # `ORDER BY m.id` is insertion order, which is what `MetricFrame.from_rows`' last-write-wins needs.
        return (
            sa.select(*_as_stored(m))
            .join(r, m.c.run_id == r.c.id)
            .where(
                m.c.experiment_id == experiment_id,
                r.c.deleted_at.is_(None),
                *_runs_among(m.c.run_id, run_ids),
                *key_filter,
            )
            .order_by(m.c.id)
        )

    def _newest_runs(
        self,
        experiment_id: models.ExperimentId,
        keys: frozenset[str] | None,
        run_ids: frozenset[models.RunId] | None,
    ) -> Iterator[AnyRow | MetricRow]:
        """Every row of each live run's series of `keys`, but of those that `_past_the_limit` finds, which are only named."""
        keys = frozenset(self.summarize_metric_keys(experiment_id)) if keys is None else keys
        if not keys:
            return
        with self._begin(autocommit=True) as conn:
            long = self._long_series(conn, experiment_id, keys, run_ids, over=2 * models.DEFAULT_SLICES)
            left_out = self._past_the_limit(conn, experiment_id, long, MetricReadSettings().max_metric_values)
            yield from self._short_series(conn, experiment_id, keys, run_ids, left_out)
            yield from _named_left_out(long, left_out)

    def fetch_metric_slices(
        self,
        experiment_id: models.ExperimentId,
        slicing: models.MetricSlicing,
        *,
        keys: frozenset[str] | None = None,
        run_ids: frozenset[models.RunId] | None,
    ) -> MetricFrame:
        """
        Each live run's series of each key: whole if two rows a slice would be no fewer, else sliced.

        The database reads every row of a sliced series, but sends back a row a slice. Of the runs with a series
        of a key to slice, those that `_past_the_limit` finds are only named (`left_out_column`).
        """
        keys = frozenset(self.summarize_metric_keys(experiment_id)) if keys is None else keys
        if not keys:
            return MetricFrame.from_rows([])
        with self._begin(autocommit=True) as conn:
            long = self._long_series(conn, experiment_id, keys, run_ids, over=2 * slicing.slices)
            rows = self._short_series(conn, experiment_id, keys, run_ids, long)
            if not long:
                return MetricFrame.from_rows(rows)
            left_out = self._past_the_limit(conn, experiment_id, long, MetricReadSettings().max_metric_values)
            sliced = {series: ends for series, ends in long.items() if series not in left_out}
            # Of each metric, the averages its own charts draw: read together, however many ways a panel's are
            # smoothed.
            smoothings = {key: tuple(sorted(slicing.smoothings(key))) for _, key in sliced}
            # Each metric is cut over the steps of its own runs, so that a long one makes no other coarser.
            spans: dict[str, list[tuple[int, int]]] = {}
            for (_, key), ends in sliced.items():
                spans.setdefault(key, []).append(ends)
            slices = {key: Slices.over(ends, slicing.slices) for key, ends in spans.items()}
            reduced = self._sliced(conn, experiment_id, set(sliced), slices, smoothings)
            return MetricFrame.from_rows(
                itertools.chain(rows, _named_left_out(long, left_out)),
                [sliced_rows(reduced, smoothings, slices, sliced)],
            )

    def _past_the_limit(
        self,
        conn: sa.Connection,
        experiment_id: models.ExperimentId,
        long: Mapping[tuple[models.RunId, str], tuple[int, int]],
        limit: int,
    ) -> set[tuple[models.RunId, str]]:
        """
        Of the `long` series (a run and a key, the newest run first), those not read: the runs of a key past its `limit`.

        A key's runs are read from the newest on while they hold at most `limit` values together, and its newest
        run however many it holds. The values are counted by their index alone, a run at a time and up to the
        limit, so what that costs is bounded by it. A key whose runs span no more steps than that is not
        counted: they hold no more values, but for steps logged again.
        """
        runs: dict[str, list[models.RunId]] = {}
        spanned = Counter[str]()
        for (run_id, key), (first, last) in long.items():
            runs.setdefault(key, []).append(run_id)
            spanned[key] += last - first + 1
        in_turn = [
            (key, turn, run_id)
            for key, of_key in runs.items()
            if spanned[key] > limit and len(of_key) > 1
            for turn, run_id in enumerate(of_key)
        ]
        if not in_turn:
            return set()
        m = self._tables[models.UnderlyingMetricTableEntry]
        columns = [("key", sa.String), ("turn", sa.Integer), ("run_id", sa.Integer)]
        named = _named(in_turn, columns, "in_turn", self._engine.dialect)
        counted = (
            sa.select(sa.func.count())
            .select_from(
                sa.select(m.c.step)
                .where(*_series(m, experiment_id, named.c.key, named.c.run_id))
                .limit(limit + 1)
                .correlate(named)
                .subquery("held")
            )
            .correlate(named)
            .scalar_subquery()
        )
        upto = (
            sa.select(named.c.key, named.c.turn, counted.label("total"))
            .where(named.c.turn == 0)
            .cte("upto", recursive=True)
        )
        upto = upto.union_all(
            sa.select(named.c.key, named.c.turn, upto.c.total + counted)
            .join(upto, sa.and_(named.c.key == upto.c.key, named.c.turn == upto.c.turn + 1))
            .where(upto.c.total < limit)
        )
        fit = sa.select(upto.c.key, upto.c.turn).where(sa.or_(upto.c.total <= limit, upto.c.turn == 0))
        read = {(key, turn) for key, turn in conn.execute(fit, execution_options=_UNCACHED)}
        return {(run_id, key) for key, turn, run_id in in_turn if (key, turn) not in read}

    def _logged_again(
        self,
        conn: sa.Connection,
        experiment_id: models.ExperimentId,
        series: Collection[tuple[models.RunId, str]],
    ) -> set[tuple[models.RunId, str]]:
        """The `series` (each a run and a key) with a step logged more than once, found by their index alone."""
        m = self._tables[models.UnderlyingMetricTableEntry]
        columns = [("run_id", sa.Integer), ("key", sa.String)]
        named = _named(series, columns, "sliced", self._engine.dialect)
        again = (
            sa.select(m.c.step)
            .where(*_series(m, experiment_id, named.c.key, named.c.run_id))
            .group_by(m.c.step)
            .having(sa.func.count() > 1)
            .correlate(named)
            .exists()
        )
        found = conn.execute(sa.select(named.c.run_id, named.c.key).where(again), execution_options=_UNCACHED)
        return {(run_id, key) for run_id, key in found}

    def _sliced(
        self,
        conn: sa.Connection,
        experiment_id: models.ExperimentId,
        series: Set[tuple[models.RunId, str]],
        slices: Mapping[str, Slices],
        smoothings: Mapping[str, Sequence[float]],
    ) -> Iterator[AnyRow]:
        """
        A `SliceRow` for each of its key's `slices` of each of the `series` (a run and a key): see `_metric_slices`.

        On Postgres in one statement however many series there are (and one more for those with a step logged
        twice), so a chart of many runs and metrics waits on the database once.
        """
        m, dialect = self._tables[models.UnderlyingMetricTableEntry], self._engine.dialect
        # Each series is named with how it is cut, and the weight of each of its averages and how far that
        # reaches: 0 where it has fewer.
        most = max(len(weights) for weights in smoothings.values())
        weights = {
            key: [
                number
                for smoothing in itertools.islice(itertools.chain(averaged, itertools.repeat(0.0)), most)
                for number in (smoothing, reach(smoothing) if smoothing else 0)
            ]
            for key, averaged in smoothings.items()
        }
        columns: list[tuple[str, type[sa.types.TypeEngine[Any]]]] = [
            ("run_id", sa.Integer),
            ("key", sa.String),
            ("origin", sa.Integer),
            ("stride", sa.Integer),
            *(
                (name, kind)
                for n in range(most)
                for name, kind in ((f"smoothing_{n}", sa.Double), (f"reach_{n}", sa.Integer))
            ),
        ]

        def of_one(
            named: Mapping[str, sa.ColumnElement[Any]], *, again: bool, named_by: sa.FromClause | None
        ) -> sa.Select[*tuple[Any, ...]]:
            return self._metric_slices(
                _series(m, experiment_id, named["key"], named["run_id"]),
                (named["origin"], named["stride"]),
                [(named[f"smoothing_{n}"], named[f"reach_{n}"]) for n in range(most)],
                again=again,
                named_by=named_by,
            )

        logged_again = self._logged_again(conn, experiment_id, series)
        for again, alike in ((False, series - logged_again), (True, logged_again)):
            if not alike:
                continue
            rows = ((run_id, key, *slices[key], *weights[key]) for run_id, key in alike)
            match sql.SqlDialect(dialect.name):
                case sql.SqlDialect.POSTGRES:
                    # Each is reduced on its own (LATERAL), in the order the index hands over its steps: a GROUP
                    # BY of them all would hold, or sort, every row of every series.
                    named = _named(list(rows), columns, "sliced", dialect)
                    each = of_one(dict(named.c.items()), again=again, named_by=named).lateral("each")
                    every = sa.select(named.c.key, named.c.run_id, *each.c).join(each, sa.true())
                    yield from conn.execute(every, execution_options=_UNCACHED)
                case sql.SqlDialect.SQLITE:
                    # SQLite has no LATERAL, and runs in this process: a statement each waits on nothing, and is
                    # its quickest.
                    bound = {name: sa.bindparam(name, type_=kind) for name, kind in columns}
                    each = of_one(bound, again=again, named_by=None).subquery("each")
                    one = sa.select(bound["key"].label("key"), bound["run_id"].label("run_id"), *each.c)
                    for row in rows:
                        yield from conn.execute(one, dict(zip(bound, row, strict=True)))

    def _metric_slices(
        self,
        series: Sequence[sa.ColumnElement[bool]],
        slices: tuple[sa.ColumnElement[int], sa.ColumnElement[int]],
        averages: Sequence[tuple[sa.ColumnElement[float], sa.ColumnElement[int]]],
        *,
        again: bool,
        named_by: sa.FromClause | None = None,
    ) -> sa.Select[*tuple[Any, ...]]:
        """
        What reads the rest of a `SliceRow` for each of the `slices` (as `Slices`) of one series.

        `series` selects its rows (`_series`).

        `named_by` is the table that names the series, if another statement reads this for each row of it.

        A sum for each of `averages` (the weight it is smoothed by, and its `reach`) follows: of the slice's
        values at 0, and above it of each weighed by how many come after it in the slice. `sliced_rows` makes
        the average of either, and carries the latter from slice to slice. `again` counts a step logged twice
        as its newest write, which costs a sort: a step logged once is its only one.
        """
        m = self._tables[models.UnderlyingMetricTableEntry]
        origin, stride = slices
        at = (m.c.step - origin) // stride
        newest = sa.func.row_number().over(partition_by=m.c.step, order_by=m.c.id.desc())
        logged = (
            sa.select(
                m.c.step,
                at.label("at"),
                m.c.value,
                # Read as stored, as `_metric_history` reads it.
                sa.type_coerce(m.c.timestamp_utc, sa.types.NullType()).label("timestamp_utc"),
                (newest if again else sa.literal(1)).label("newest"),
            )
            .where(*series)
            .correlate(named_by)
            .subquery("logged")
        )
        after = sa.func.row_number().over(partition_by=logged.c.at, order_by=logged.c.step.desc()) - 1
        numbers = (
            sa.select(*logged.c, after.label("after"))
            .where(_is_number(logged.c.value), logged.c.newest == 1)
            .subquery("numbers")
        )
        value = numbers.c.value

        def weighed(
            smoothing: sa.ColumnElement[float], reach: sa.ColumnElement[int]
        ) -> sa.ColumnElement[float]:
            # A weight that is negligible is left out, and so is a value that even the least weight left would
            # make too small for a float: Postgres refuses such a product, rather than calling it 0.
            least = float(np.finfo(np.float64).tiny) / NEGLIGIBLE
            matters = sa.and_(numbers.c.after < reach, sa.func.abs(value) > least)
            by = sa.cast(smoothing, sa.Double)
            product = value * (1 - by) * sa.func.power(by, numbers.c.after)
            return sa.func.sum(sa.case((smoothing == 0, value), (matters, product), else_=0.0))

        return sa.select(
            numbers.c.at,
            sa.func.min(value),
            sa.func.max(value),
            sa.func.min(numbers.c.timestamp_utc),
            sa.func.max(numbers.c.timestamp_utc),
            sa.func.count(),
            *(weighed(smoothing, reach).label(f"sum_{n}") for n, (smoothing, reach) in enumerate(averages)),
        ).group_by(numbers.c.at)

    def _long_series(
        self,
        conn: sa.Connection,
        experiment_id: models.ExperimentId,
        keys: frozenset[str],
        run_ids: frozenset[models.RunId] | None,
        *,
        over: int,
    ) -> dict[tuple[models.RunId, str], tuple[int, int]]:
        """
        The live runs' series of `keys` of more than `over` rows, by run and key: the first step of each and its last.

        A long series is told from a short one by a walk of the index that stops a row past the limit: what it
        costs is bounded by the limit, never by how long the series is. Its ends are probed only for the long
        ones, which come the newest run first.
        """
        m, r = self._tables[models.UnderlyingMetricTableEntry], self._tables[models.Run]
        logged = _named_keys(keys, self._engine.dialect)
        series = (
            sa.select(r.c.id.label("run_id"), logged.c.key, r.c.created_at)
            .select_from(logged.join(r, sa.true()))
            .where(*_live_runs(r, experiment_id), *_runs_among(r.c.id, run_ids))
            .subquery("series")
        )

        def nth_step(order: sa.UnaryExpression[int], nth: int) -> sa.ScalarSelect[Any]:
            return (
                sa.select(m.c.step)
                .where(*_series(m, experiment_id, series.c.key, series.c.run_id))
                .order_by(order)
                .limit(1)
                .offset(nth)
                .correlate(series)
                .scalar_subquery()
            )

        ends = (
            sa.select(
                series.c.run_id, series.c.key, nth_step(m.c.step.asc(), 0), nth_step(m.c.step.desc(), 0)
            )
            .where(nth_step(m.c.step.asc(), over).is_not(None))
            .order_by(series.c.created_at.desc(), series.c.run_id.desc())
        )
        return {
            (run_id, key): (first, last)
            for run_id, key, first, last in conn.execute(ends, execution_options=_UNCACHED)
        }

    def _short_series(
        self,
        conn: sa.Connection,
        experiment_id: models.ExperimentId,
        keys: frozenset[str],
        run_ids: frozenset[models.RunId] | None,
        long: Collection[tuple[models.RunId, str]],
    ) -> Iterator[AnyRow]:
        """Every row of the live runs' series of `keys` but the `long` ones, whose rows are never visited."""
        if not long:
            yield from conn.execute(self._metric_history(experiment_id, keys, run_ids))
            return
        m, r = self._tables[models.UnderlyingMetricTableEntry], self._tables[models.Run]
        columns = [("run_id", sa.Integer), ("key", sa.String)]
        left_out = _named(long, columns, "long_series", self._engine.dialect)
        logged = _named_keys(keys, self._engine.dialect)
        short = (
            sa.select(r.c.id.label("run_id"), logged.c.key)
            .select_from(logged.join(r, sa.true()))
            .where(
                *_live_runs(r, experiment_id),
                *_runs_among(r.c.id, run_ids),
                sa.tuple_(r.c.id, logged.c.key).not_in(sa.select(left_out.c.run_id, left_out.c.key)),
            )
            .subquery("short")
        )
        yield from conn.execute(
            sa.select(*_as_stored(m))
            .select_from(short.join(m, sa.and_(*_series(m, experiment_id, short.c.key, short.c.run_id))))
            .order_by(m.c.id),
            execution_options=_UNCACHED,
        )

    def check_stored_timestamps(self) -> None:
        """
        Raise unless the driver returns a stored metric timestamp as an ISO string or an aware datetime (#468).

        `_metric_history` reads the timestamp column raw, for speed, and `MetricFrame.from_rows` accepts exactly those two
        forms. A driver that returns anything else would fail deep in a chart, so startup checks one stored row. An
        empty experiment has nothing to check, so this passes until something is logged.
        """
        m = self._tables[models.UnderlyingMetricTableEntry]
        rows = self._execute(sa.select(sa.type_coerce(m.c.timestamp_utc, sa.types.NullType())).limit(1))
        if not rows:
            return
        ((value,),) = rows
        if isinstance(value, str) or (isinstance(value, datetime) and value.tzinfo is not None):
            return
        msg = f"the driver returned a stored timestamp as {type(value).__name__}, not an ISO string or aware datetime"
        raise RuntimeError(msg)

    def _metric_ends(
        self,
        experiment_id: models.ExperimentId,
        keys: frozenset[str] | None,
        run_ids: frozenset[models.RunId] | None,
        *,
        latest: bool,
    ) -> list[MetricRow]:
        """
        Each live run's last (or first) row of each key, found by one probe through the index per run and key.

        The probe is only an ordered read of the key's series: the first row in step order is the newest write of
        its step, so it is the answer unless its value is missing. A key whose last value is missing (a NaN, the
        last step of a diverged run) is settled by `_settled_ends`, which walks back to the last value there is.
        """
        if keys is not None and not keys:
            return []
        m, r = self._tables[models.UnderlyingMetricTableEntry], self._tables[models.Run]
        # Asked for by name, the keys are probed directly; only "every metric" has to find out which keys there are.
        logged = _distinct_keys(m, experiment_id) if keys is None else _named_keys(keys, self._engine.dialect)
        end = (m.c.step.desc() if latest else m.c.step.asc(), m.c.id.desc())
        if self._engine.dialect.name == "postgresql":
            # One lateral probe per run and key, reading the end row's own columns: no second lookup by its id (#373).
            end_row = (
                sa.select(m.c.step, m.c.value, m.c.timestamp_utc)
                .where(*_series(m, experiment_id, logged.c.key, r.c.id))
                .order_by(*end)
                .limit(1)
                .correlate(logged, r)
                .lateral("end_row")
            )
            ends_of = (
                sa.select(
                    r.c.id.label("run_id"),
                    end_row.c.step,
                    logged.c.key,
                    end_row.c.value,
                    end_row.c.timestamp_utc,
                )
                .select_from(logged.join(r, sa.true()).join(end_row, sa.true()))
                .where(
                    logged.c.key.is_not(None), *_live_runs(r, experiment_id), *_runs_among(r.c.id, run_ids)
                )
            )
        else:
            # SQLite has no LATERAL: the end row is found, then read by its id, as before.
            end_id = (
                sa.select(m.c.id)
                .where(*_series(m, experiment_id, logged.c.key, r.c.id))
                .order_by(*end)
                .limit(1)
                .correlate(logged, r)
                .scalar_subquery()
            )
            ends = (
                sa.select(r.c.id.label("run_id"), logged.c.key.label("key"), end_id.label("end_id"))
                .select_from(logged.join(r, sa.true()))
                .where(
                    logged.c.key.is_not(None), *_live_runs(r, experiment_id), *_runs_among(r.c.id, run_ids)
                )
                .cte("ends")
            )
            found = m.alias("found")

            def of_the_end(column: sa.ColumnElement[Any]) -> sa.ScalarSelect[Any]:
                return sa.select(column).where(found.c.id == ends.c.end_id).correlate(ends).scalar_subquery()

            ends_of = sa.select(
                ends.c.run_id,
                of_the_end(found.c.step).label("step"),
                ends.c.key,
                of_the_end(found.c.value).label("value"),
                of_the_end(found.c.timestamp_utc).label("timestamp_utc"),
            ).where(ends.c.end_id.is_not(None))
        rows = [MetricRow._make(row) for row in self._execute(ends_of, uncached=keys is not None)]
        unsettled = {(row.run_id, row.key) for row in rows if row.value is None or math.isnan(row.value)}
        if not unsettled:
            return [row for row in rows if row.value is not None]
        settled = {
            (row.run_id, row.key): row
            for row in self._settled_ends(experiment_id, sorted(unsettled), latest=latest)
        }
        kept = [row for row in rows if (row.run_id, row.key) not in unsettled and row.value is not None]
        return kept + [settled[pair] for pair in unsettled if pair in settled]

    def _settled_ends(
        self, experiment_id: models.ExperimentId, pairs: Sequence[tuple[models.RunId, str]], *, latest: bool
    ) -> list[MetricRow]:
        """
        For each of `pairs` (a run and a key), its last (or first) row that is a number, by a probe through the index.

        Only for the pairs whose last row is missing (a NaN, the last step of a diverged run), so that is all it reads,
        however many runs and keys were asked for. The probe walks back over the series to the last value there is: a
        series that ends in a long stretch of missing values reads that stretch. A step logged twice (a re-sent batch)
        counts as its newest write, as in `MetricFrame.from_rows`.
        """
        m = self._tables[models.UnderlyingMetricTableEntry]
        named = _named(pairs, [("run_id", sa.Integer), ("key", sa.String)], "unsettled", self._engine.dialect)
        end = (m.c.step.desc() if latest else m.c.step.asc(), m.c.id.desc())
        rewritten = m.alias("rewritten")
        # The newest write of a step is the one that counts, a missing value included: that step then has none.
        newest_write = ~sa.exists().where(
            *_series(rewritten, experiment_id, m.c.key, m.c.run_id),
            rewritten.c.step == m.c.step,
            rewritten.c.id > m.c.id,
        )

        def at_the_end(column: sa.ColumnElement[Any]) -> sa.ScalarSelect[Any]:
            return (
                sa.select(column)
                .where(
                    *_series(m, experiment_id, named.c.key, named.c.run_id),
                    _is_number(m.c.value),
                    newest_write,
                )
                .order_by(*end)
                .limit(1)
                .correlate(named)
                .scalar_subquery()
            )

        ends = sa.select(
            named.c.run_id,
            at_the_end(m.c.step).label("step"),
            named.c.key,
            at_the_end(m.c.value).label("value"),
            at_the_end(m.c.timestamp_utc).label("timestamp_utc"),
        ).subquery("ends")
        rows = self._execute(
            sa.select(*(ends.c[f] for f in MetricRow._fields)).where(ends.c.value.is_not(None)), uncached=True
        )
        return [MetricRow._make(row) for row in rows]

    def _metric_summaries(
        self,
        experiment_id: models.ExperimentId,
        keys: frozenset[str] | None,
        run_ids: frozenset[models.RunId] | None,
        summarize: Callable[[sa.ColumnElement[Any]], sa.ColumnElement[Any]],
    ) -> list[MetricRow]:
        """
        One row per live run and key: `summarize` of its values, at its last step.

        The database reads every step of the keys asked for and sends back a row per run and key.
        A step logged twice (a re-sent batch) counts as its newest write, as in `MetricFrame.from_rows`.
        """
        m, r = self._tables[models.UnderlyingMetricTableEntry], self._tables[models.Run]
        key_filter = _among_keys(m.c.key, keys)
        written = (
            sa.select(
                m.c.run_id,
                m.c.key,
                m.c.step,
                m.c.value,
                m.c.timestamp_utc,
                sa.func.row_number()
                .over(partition_by=(m.c.run_id, m.c.key, m.c.step), order_by=m.c.id.desc())
                .label("newest"),
            )
            .join(r, m.c.run_id == r.c.id)
            .where(
                m.c.experiment_id == experiment_id,
                r.c.deleted_at.is_(None),
                *_runs_among(m.c.run_id, run_ids),
                *key_filter,
            )
            .subquery("written")
        )
        rows = self._execute(
            sa.select(
                written.c.run_id,
                sa.func.max(written.c.step).label("step"),
                written.c.key,
                summarize(written.c.value).label("value"),
                sa.func.max(written.c.timestamp_utc).label("timestamp_utc"),
            )
            .where(written.c.newest == 1, _is_number(written.c.value))
            .group_by(written.c.run_id, written.c.key)
        )
        return [MetricRow._make(row) for row in rows]

    def metric_series(
        self,
        experiment_id: models.ExperimentId,
        *,
        run_id: models.RunId,
        key: str,
        after: tuple[int, int] | None,
        limit: int,
    ) -> list[models.UnderlyingMetricTableEntry]:
        """A page of one run's values under `key`, by `(step, id)`: sought by `(experiment_id, key, run_id, step)`."""
        table = self._tables[models.UnderlyingMetricTableEntry]
        page = self._series(table, experiment_id, run_id=run_id, key=key)
        return self._fetch(
            models.UnderlyingMetricTableEntry,
            page.where(*_after_step(table, after)).order_by(table.c.step, table.c.id).limit(limit),
        )

    def _series(
        self, table: sa.Table, experiment_id: models.ExperimentId, *, run_id: models.RunId, key: str
    ) -> sa.Select[Any]:
        """One series of a per-step table, unordered: one run's rows under one key, while the run is live."""
        runs = self._tables[models.Run]
        live = sa.exists(sa.select(runs.c.id).where(runs.c.id == run_id, runs.c.deleted_at.is_(None)))
        return sa.select(table).where(
            table.c.experiment_id == experiment_id, table.c.key == key, table.c.run_id == run_id, live
        )

    def summarize_metric_keys(self, experiment_id: models.ExperimentId) -> list[str]:
        """Every metric key logged in an experiment (non-deleted runs), sorted, without judging or fetching any."""
        m, r = self._tables[models.UnderlyingMetricTableEntry], self._tables[models.Run]
        keys = _logged_keys(m, r, experiment_id)
        return [key for (key,) in self._execute(sa.select(keys.c.key).order_by(keys.c.key))]

    def summarize_metric_steps(
        self, experiment_id: models.ExperimentId, keys: frozenset[str]
    ) -> list[MetricKeySummary]:
        """
        How many steps each of `keys` logged in a run, at most: the longest span of steps, judged on the newest runs.

        Only `keys` are probed, so the reads are bounded by how many keys are asked for and by `SUMMARY_RUNS`. A key
        no live run logged comes back with 0.
        """
        if not keys:
            return []
        m, r = self._tables[models.UnderlyingMetricTableEntry], self._tables[models.Run]
        named = _named_keys(keys, self._engine.dialect)
        # Judged on the newest runs only, so what it reads is bounded by `SUMMARY_RUNS`, not by how many runs there are.
        newest = (
            sa.select(r.c.id.label("run_id"))
            .where(*_live_runs(r, experiment_id))
            .order_by(r.c.created_at.desc(), r.c.id.desc())
            .limit(models.SUMMARY_RUNS)
            .subquery("newest")
        )
        first_step, last_step = (
            sa.select(extent(m.c.step))
            .where(*_series(m, experiment_id, named.c.key, newest.c.run_id))
            .correlate(named, newest)
            .scalar_subquery()
            for extent in (sa.func.min, sa.func.max)
        )
        longest = (
            sa.select(sa.func.max(last_step - first_step + 1))
            .select_from(newest)
            .correlate(named)
            .scalar_subquery()
        )
        rows = self._execute(
            sa.select(named.c.key, sa.func.coalesce(longest, 0)).order_by(named.c.key), uncached=True
        )
        return [MetricKeySummary(key, max_steps_per_run) for key, max_steps_per_run in rows]

    def _of_kind(self, kind: SeriesKind) -> sa.Table:
        """The per-step table a `kind` of series is in."""
        match kind:
            case SeriesKind.METRICS:
                return self._tables[models.UnderlyingMetricTableEntry]
            case SeriesKind.HISTOGRAMS:
                return self._tables[models.UnderlyingHistogramTableEntry]
            case SeriesKind.ARTIFACTS:
                return self._tables[models.Artifact]

    def series_marks(
        self,
        experiment_id: models.ExperimentId,
        kind: SeriesKind,
        keys: frozenset[str],
        *,
        run_ids: frozenset[models.RunId] | None,
    ) -> list[SeriesMark]:
        """How far each live run's series of each of `keys` has been written, by one probe of the index for each."""
        if not keys:
            return []
        table, r = self._of_kind(kind), self._tables[models.Run]
        named = _named_keys(keys, self._engine.dialect)
        newest = (
            sa.select(table.c.id)
            .where(*_series(table, experiment_id, named.c.key, r.c.id), *_at_a_step(table))
            .order_by(table.c.step.desc(), table.c.id.desc())
            .limit(1)
            .correlate(named, r)
            .scalar_subquery()
        )
        rows = self._execute(
            sa.select(r.c.id, named.c.key, newest, r.c.rewrites)
            .select_from(named.join(r, sa.true()))
            .where(*_live_runs(r, experiment_id), *_runs_among(r.c.id, run_ids)),
            uncached=True,
        )
        return [SeriesMark._make(row) for row in rows if row[2] is not None]

    def fetch_series_bands(
        self, experiment_id: models.ExperimentId, reads: Sequence[models.SeriesBandRead]
    ) -> list[list[models.SeriesBand]]:
        """
        For each of `reads`, per live run and group, the spread of its keys' values over a grid of its steps.

        A key counts in a cell if its newest write there is a number, a step logged twice counting its newest write as
        in `MetricFrame.from_rows`. The quantiles are nearest-rank. What it reads is an ordered probe of the index for
        each key, run and cell (the key's newest write in the cell), and one pass over those values, so it does not
        grow with the steps a run trained, and a run that logs every 50 steps is as well covered as one that logs every
        step. Two statements, however many `reads` there are: where each one's grid runs, and the bands.

        A read of `every_value` has all of them counted, a batch sent again after a failure once: of the runs with many,
        those that `_past_the_limit` finds of any of its keys are not read, and have a band of none (`SeriesBand.unread`).
        """
        bands: list[list[models.SeriesBand]] = [[] for _ in reads]
        left_out = self._bands_left_out(experiment_id, reads)
        for (at, run_id), step in left_out.items():
            bands[at] += (
                models.SeriesBand.unread(run_id, label, step)
                for label in sorted(set(reads[at].groups.values()))
            )
        labels = {(at, label) for at, read in enumerate(reads) for label in read.groups.values()}
        groups = dict(enumerate(sorted(labels)))
        in_runs = [
            (at, run_id)
            for at, read in enumerate(reads)
            for run_id in sorted(read.run_ids)
            if (at, run_id) not in left_out
        ]
        if not groups or not in_runs:
            return bands
        m, r, dialect = (
            self._tables[models.UnderlyingMetricTableEntry],
            self._tables[models.Run],
            self._engine.dialect,
        )
        group_ids = {group: grp for grp, group in groups.items()}
        grids = {at: read.grid for at, read in enumerate(reads)}
        logged = _named(
            [
                (at, key, group_ids[at, label])
                for at, read in enumerate(reads)
                for key, label in sorted(read.groups.items())
            ],
            [("read", sa.Integer), ("key", sa.String), ("grp", sa.Integer)],
            "logged",
            dialect,
        )
        asked = _named(in_runs, [("read", sa.Integer), ("run_id", sa.Integer)], "asked", dialect)
        runs = (
            sa.select(asked.c.read, r.c.id.label("run_id"))
            .join(r, r.c.id == asked.c.run_id)
            .where(*_live_runs(r, experiment_id))
            .subquery("runs")
        )
        series = logged.join(runs, runs.c.read == logged.c.read)

        def an_end_of_the_series(order: sa.UnaryExpression[int]) -> sa.ScalarSelect[Any]:
            return (
                sa.select(m.c.step)
                .where(*_series(m, experiment_id, logged.c.key, runs.c.run_id))
                .order_by(order)
                .limit(1)
                .correlate(logged, runs)
                .scalar_subquery()
            )

        ends = (
            sa.select(
                logged.c.read,
                an_end_of_the_series(m.c.step.asc()).label("first"),
                an_end_of_the_series(m.c.step.desc()).label("last"),
            )
            .select_from(series)
            .subquery("ends")
        )
        cells = [
            (at, *cell)
            for at, first, last in self._execute(
                sa.select(ends.c.read, sa.func.min(ends.c.first), sa.func.max(ends.c.last))
                .where(ends.c.first.is_not(None))
                .group_by(ends.c.read),
                uncached=True,
            )
            for cell in _grid_cells(first, last, grids[at])
        ]
        if not cells:
            return bands
        at_cell = _named(
            cells, [("read", sa.Integer), ("after", sa.Integer), ("until", sa.Integer)], "cells", dialect
        )
        # The newest write of each key in each run's cell: one ordered probe of the index per combination, with
        # nothing in it but the cell's bounds, so the planner has no other plan to choose.
        newest_value = (
            sa.select(m.c.value)
            .where(
                *_series(m, experiment_id, logged.c.key, runs.c.run_id),
                m.c.step > at_cell.c.after,
                m.c.step <= at_cell.c.until,
            )
            .order_by(m.c.step.desc(), m.c.id.desc())
            .limit(1)
            .correlate(logged, runs, at_cell)
            .scalar_subquery()
        )
        # `OFFSET 0` keeps the databases from folding the probe into each place its value is used, which would run it
        # again for each; and the value is read by the probe itself, since a join back to the table is one Postgres
        # may plan as a scan of every experiment's rows.
        every_value = [at for at, read in enumerate(reads) if read.every_value]
        in_cells = series.join(at_cell, at_cell.c.read == logged.c.read)
        columns = runs.c.run_id, logged.c.grp, at_cell.c.until.label("step"), logged.c.key
        newest = (
            sa.select(*columns, newest_value.label("value"))
            .select_from(in_cells)
            .where(at_cell.c.read.not_in(every_value))
            .offset(0)
            .subquery("newest")
        )
        # Its time tells two values logged at one step (a run's step moves only as it logs) from one sent twice.
        every = (
            sa.select(*columns, m.c.value, m.c.step.label("logged_at"), m.c.timestamp_utc)
            .select_from(
                in_cells.join(
                    m,
                    sa.and_(
                        *_series(m, experiment_id, logged.c.key, runs.c.run_id),
                        m.c.step > at_cell.c.after,
                        m.c.step <= at_cell.c.until,
                    ),
                )
            )
            .where(at_cell.c.read.in_(every_value))
            .distinct()
            .subquery("every")
        )
        written = sa.union_all(
            sa.select(newest), sa.select(*(every.c[column.name] for column in newest.c))
        ).subquery("written")
        cell = (written.c.run_id, written.c.grp, written.c.step)
        ranked = (
            sa.select(
                *written.c,
                sa.func.row_number()
                .over(partition_by=cell, order_by=(written.c.value, written.c.key))
                .label("rank"),
                sa.func.count().over(partition_by=cell).label("n"),
            )
            .where(_is_number(written.c.value))
            .subquery("ranked")
        )

        def at_rank(
            position: sa.ColumnElement[Any], column: sa.ColumnElement[Any] = ranked.c.value
        ) -> sa.ColumnElement[Any]:
            return sa.func.min(sa.case((ranked.c.rank == position, column)))

        def nearest_rank(percent: int) -> sa.ColumnElement[Any]:
            # ceil(n * percent / 100) is (x - x % 100) / 100 for x = n * percent + 99: the division then comes out whole on
            # every database, where dividing a non-whole number by 100 is done as a float on one and rounded on another.
            total = ranked.c.n * percent + 99
            return sa.cast((total - total % 100) / 100, sa.Integer)

        rows = self._execute(
            sa.select(
                ranked.c.run_id,
                ranked.c.grp,
                ranked.c.step,
                sa.func.max(ranked.c.n),
                at_rank(sa.literal(1)),
                at_rank(nearest_rank(25)),
                at_rank(nearest_rank(50)),
                at_rank(nearest_rank(75)),
                at_rank(ranked.c.n),
                sa.func.avg(ranked.c.value),
                at_rank(sa.literal(1), ranked.c.key),
                at_rank(ranked.c.n, ranked.c.key),
            )
            .group_by(ranked.c.run_id, ranked.c.grp, ranked.c.step)
            .order_by(ranked.c.run_id, ranked.c.grp, ranked.c.step),
            uncached=True,
        )
        for run_id, grp, *rest in rows:
            at, label = groups[grp]
            bands[at].append(models.SeriesBand._make((run_id, label, *rest)))
        return bands

    def _bands_left_out(
        self, experiment_id: models.ExperimentId, reads: Sequence[models.SeriesBandRead]
    ) -> dict[tuple[int, models.RunId], int]:
        """The runs that `reads` of every value are not to read (`_past_the_limit`), by read and run: each one's first step."""
        asked = {
            (run_id, key)
            for read in reads
            if read.every_value
            for run_id in read.run_ids
            for key in read.groups
        }
        if not asked:
            return {}
        run_ids, keys = map(frozenset, zip(*asked, strict=True))
        with self._begin(autocommit=True) as conn:
            over = self._long_series(conn, experiment_id, keys, run_ids, over=2 * models.DEFAULT_SLICES)
            long = {series: ends for series, ends in over.items() if series in asked}
            past = self._past_the_limit(conn, experiment_id, long, MetricReadSettings().max_metric_values)
        return {
            (at, run_id): long[run_id, key][0]
            for run_id, key in sorted(past)
            for at, read in enumerate(reads)
            if read.every_value and run_id in read.run_ids and key in read.groups
        }

    def fetch_histograms(
        self,
        experiment_id: models.ExperimentId,
        *,
        runs: Mapping[str, Set[models.RunId]],
        max_steps: int,
    ) -> list[models.UnderlyingHistogramTableEntry]:
        """
        The histograms the (non-deleted) runs of each key in `runs` logged under it, thinned to about `max_steps` a run.

        What bounds a render's cost however long a run has trained: the thinning is done here, in the database,
        and only the histograms that survive it are read back -- the payloads of the rest never leave the table.
        A run and key with at most `max_steps` steps keep all of them. A longer one keeps every `stride`-th step
        (counting from its first) and always its latest, where `stride` is the smallest power of two that fits:
        a power of two, so the steps kept stay put while a run trains, until the stride doubles, instead of every
        poll picking a different set.
        """
        wanted = [(key, run_id) for key, of_key in runs.items() for run_id in of_key]
        if not wanted:
            return []
        h, r = self._tables[models.UnderlyingHistogramTableEntry], self._tables[models.Run]
        # Each key of its own runs, all in one statement: a chart shows the newest runs that logged its own.
        named = _named(wanted, [("key", sa.String), ("run_id", sa.Integer)], "wanted", self._engine.dialect)
        # A batch the client re-sent after a failure holds a step twice: the newest write wins, as it does for metrics.
        latest = (
            sa.select(sa.func.max(h.c.id).label("id"))
            .select_from(named)
            .join(h, sa.and_(*_series(h, experiment_id, named.c.key, named.c.run_id)))
            .join(r, h.c.run_id == r.c.id)
            .where(r.c.deleted_at.is_(None))
            .group_by(h.c.run_id, h.c.key, h.c.step)
            .subquery("latest")
        )
        series = (h.c.run_id, h.c.key)
        ranked = (
            sa.select(
                h.c.id,
                sa.func.row_number().over(partition_by=series, order_by=h.c.step).label("position"),
                sa.func.count().over(partition_by=series).label("total"),
            )
            .join(latest, h.c.id == latest.c.id)
            .subquery("ranked")
        )
        # Explicitly 64-bit: Postgres' driver casts an integer bound against `total` to `INTEGER`, which `max_steps << k`
        # outgrows (sqlite has no such limit, so only Postgres can tell).
        stride = sa.case(
            *(
                (
                    ranked.c.total <= sa.literal(max_steps << k, sa.BigInteger),
                    sa.literal(1 << k, sa.BigInteger),
                )
                for k in range(_STRIDE_DOUBLINGS)
            ),
            else_=sa.literal(1 << _STRIDE_DOUBLINGS, sa.BigInteger),
        )
        kept = sa.select(ranked.c.id).where(
            sa.or_((ranked.c.position - 1) % stride == 0, ranked.c.position == ranked.c.total)
        )
        return self._fetch(
            models.UnderlyingHistogramTableEntry,
            sa.select(h).where(h.c.id.in_(kept)).order_by(h.c.run_id, h.c.key, h.c.step),
            no_validate=True,
            uncached=True,
        )

    def summarize_histogram_keys(self, experiment_id: models.ExperimentId) -> list[str]:
        """Every histogram key logged in an experiment (non-deleted runs), sorted, without fetching any."""
        keys = _logged_keys(
            self._tables[models.UnderlyingHistogramTableEntry], self._tables[models.Run], experiment_id
        )
        return [key for (key,) in self._execute(sa.select(keys.c.key).order_by(keys.c.key))]

    def log_hyperparams(self, hyperparams: models.NewHyperParams) -> models.HyperParams:
        """
        Log a run's hyperparameters, once: the run's first are kept, and returned again to a later call.

        One at a time per run (`_lock_live`), so two processes sharing a run cannot both store theirs. A caller
        compares what comes back with what it sent to know whether its own were kept.
        """
        _log.debug("Logging hyperparameters for experiment %s", hyperparams.experiment_id)
        table = self._tables[models.HyperParams]
        with self._begin() as conn:
            self._lock_live(conn, models.Run, hyperparams.run_id)
            if (
                existing := conn.execute(sa.select(table).where(table.c.run_id == hyperparams.run_id))
                .mappings()
                .first()
            ):
                return sql.construct(models.HyperParams, existing)
            created = sql.construct(
                models.HyperParams, conn.execute(sql.insert(table, hyperparams)).mappings().one()
            )
        self._touch({hyperparams.experiment_id}, _Touch.ACTIVITY)
        return created

    def fetch_hyperparams(
        self, experiment_id: models.ExperimentId, *, run_ids: frozenset[models.RunId] | None
    ) -> Iterator[models.HyperParams]:
        """Every (non-deleted) run's hyperparameters for an experiment."""
        h, r = self._tables[models.HyperParams], self._tables[models.Run]
        yield from self._fetch(
            models.HyperParams,
            sa.select(h)
            .join(r, h.c.run_id == r.c.id)
            .where(
                h.c.experiment_id == experiment_id,
                r.c.deleted_at.is_(None),
                *_runs_among(h.c.run_id, run_ids),
            ),
        )

    def record_run_context(self, context: models.NewRunContext) -> models.RunContext:
        """Record what produced a run, once: the run's first context is kept, as its first hyperparameters are."""
        table = self._tables[models.RunContext]
        with self._begin() as conn:
            self._lock_live(conn, models.Run, context.run_id)
            if (
                existing := conn.execute(sa.select(table).where(table.c.run_id == context.run_id))
                .mappings()
                .first()
            ):
                return sql.construct(models.RunContext, existing)
            return sql.construct(models.RunContext, conn.execute(sql.insert(table, context)).mappings().one())

    def fetch_run_contexts(
        self, experiment_id: models.ExperimentId, *, run_ids: frozenset[models.RunId]
    ) -> list[models.RunContext]:
        """
        The recorded contexts of those of `run_ids` that are live runs of the experiment.

        `run_ids` is required, not "every run": a context lists every installed package, so it is read for the runs a
        page shows (compared, say), found by the unique `run_id` each one has.
        """
        c, r = self._tables[models.RunContext], self._tables[models.Run]
        return list(
            self._fetch(
                models.RunContext,
                sa.select(c)
                .join(r, c.c.run_id == r.c.id)
                .where(c.c.experiment_id == experiment_id, r.c.deleted_at.is_(None), c.c.run_id.in_(run_ids)),
            )
        )

    def has_run_contexts(self, experiment_id: models.ExperimentId) -> bool:
        """Whether any live run of the experiment recorded a context: a probe of its first, not a read of them."""
        c, r = self._tables[models.RunContext], self._tables[models.Run]
        recorded = (
            sa.select(c.c.run_id)
            .join(r, c.c.run_id == r.c.id)
            .where(c.c.experiment_id == experiment_id, r.c.deleted_at.is_(None))
        )
        return any(found for (found,) in self._execute(sa.select(sa.exists(recorded))))

    def get_or_create_page[D, C](
        self,
        page_type: type[models.Page[D, C]],
        *,
        run_id: models.RunId | None = None,
        experiment_id: models.ExperimentId | None = None,
        project_id: models.ProjectId | None = None,
        new_page_type: type[models.NewPage[D, C]] | None = None,
    ) -> models.Page[D, C]:
        field, value = _resolve_page_scope(run_id=run_id, experiment_id=experiment_id, project_id=project_id)
        if field == "project_id":
            # A page of a project is a comparison, which is someone's. Were there a shared one (`owner_id` NULL, as an
            # experiment's is), `_page_repository.ref_of` would take it for a comparison it cannot load.
            msg = "A project's pages are comparisons, which are someone's: save one with `create_comparison`"
            raise ValueError(msg)
        pages = self._tables[models.Page]
        # The shared page only: every named view of it (`owner_id` set) is its own `Page` row with
        # the same scope, reached through `get_view` instead.
        shared = (
            sa.select(pages)
            .where(pages.c[field] == value, pages.c.owner_id.is_(None))
            .order_by(pages.c.id)
            .limit(1)
        )
        if existing := self._fetch(page_type, shared):
            return existing[0]

        _log.warning("Inserting new page model for %s = %s", field, value)
        # Insert-ignoring-conflicts, then re-select -- exactly `get_or_create_user`'s own pattern, and
        # for the same reason: two callers racing the check above (e.g. a page load and a script both
        # reaching the same brand-new experiment before either has created its shared page) would
        # otherwise both insert one, leaving two "the" shared pages for one scope. The partial
        # unique index on {field} WHERE owner_id IS NULL (this class's own `__init__`) turns the
        # loser's insert into a no-op instead, and the re-select returns whichever one actually won.
        new_page_fields: dict[str, Any] = {field: value}
        new_page = (new_page_type or models.NewPage[D, C])(**new_page_fields)
        self._execute(self._insert_ignoring_conflicts(pages).values(sql.row_values(new_page)))
        (created,) = self._fetch(page_type, shared)
        return created

    def create_view[D, C](
        self, page_type: type[models.Page[D, C]], view: models.NewPage[D, C]
    ) -> models.Page[D, C]:
        """Save `view` -- a named, owned copy of a page's panels and settings -- as its own page."""
        if view.owner_id is None or not view.name:
            msg = "A view needs an owner and a name"
            raise ValueError(msg)
        _resolve_page_scope(run_id=view.run_id, experiment_id=view.experiment_id, project_id=view.project_id)
        (created,) = self._fetch(page_type, sql.insert(self._tables[models.Page], view))
        return created

    def create_comparison[D, C](
        self,
        page_type: type[models.Page[D, C]],
        comparison: models.NewPage[D, C],
        run_ids: frozenset[models.RunId],
    ) -> models.Page[D, C]:
        """Save `comparison` -- a named, owned page scoped to a project -- with the runs of `run_ids` that can be members."""
        if comparison.owner_id is None or not comparison.name:
            msg = "A comparison needs an owner and a name"
            raise ValueError(msg)
        field, project_id = _resolve_page_scope(
            run_id=comparison.run_id, experiment_id=comparison.experiment_id, project_id=comparison.project_id
        )
        if field != "project_id":
            msg = "A comparison is scoped to a project"
            raise ValueError(msg)
        with self._begin() as conn:
            row = conn.execute(sql.insert(self._tables[models.Page], comparison)).mappings().one()
            created = sql.construct(page_type, row)
            self._add_members(
                conn, created.id, models.ProjectId(project_id), run_ids, added_by=comparison.owner_id
            )
        return created

    def comparison_runs(self, page_id: models.ViewId) -> list[models.Run]:
        """
        The members of a comparison that are still there, newest first.

        A member is shown while its run and its experiment are not deleted (restoring either brings it back) and its
        experiment is in the comparison's own project: an experiment can be moved to another project, and its runs must
        not follow it into a comparison of people who can no longer see it.
        """
        pages, members, runs, experiments = (
            self._tables[m] for m in (models.Page, models.ComparisonRun, models.Run, models.Experiment)
        )
        return self._fetch(
            models.Run,
            sa.select(runs)
            .select_from(
                members.join(pages, pages.c.id == members.c.page_id)
                .join(runs, runs.c.id == members.c.run_id)
                .join(experiments, experiments.c.id == runs.c.experiment_id)
            )
            .where(
                members.c.page_id == page_id,
                runs.c.deleted_at.is_(None),
                experiments.c.deleted_at.is_(None),
                experiments.c.project_id == pages.c.project_id,
            )
            .order_by(runs.c.created_at.desc(), runs.c.id.desc()),
        )

    def add_comparison_runs(
        self, page_id: models.ViewId, run_ids: frozenset[models.RunId], *, added_by: models.UserId
    ) -> int:
        """Add the runs of `run_ids` that belong to the comparison's project and are still there; how many were new."""
        pages = self._tables[models.Page]
        with self._begin() as conn:
            # A write first, which changes nothing but locks the page until this commits: two adds to one comparison are
            # counted one after the other, and on SQLite the transaction holds the write lock from its first statement. A
            # read first could not wait for a lock another writer (a training run's metrics) holds, and SQLite fails the
            # insert after it at once ("database is locked").
            project_id = conn.execute(
                sa.update(pages)
                .where(pages.c.id == page_id, pages.c.owner_id.is_not(None))
                .values(id=pages.c.id)
                .returning(pages.c.project_id)
            ).scalar_one_or_none()
            if project_id is None:
                msg = f"Comparison {page_id} does not exist"
                raise ValueError(msg)
            return self._add_members(conn, page_id, project_id, run_ids, added_by=added_by)

    def _add_members(
        self,
        conn: sa.Connection,
        page_id: models.ViewId,
        project_id: models.ProjectId,
        run_ids: frozenset[models.RunId],
        *,
        added_by: models.UserId,
    ) -> int:
        """`add_comparison_runs` on `conn`, so that `create_comparison` can add a comparison's first members in its transaction."""
        members, runs, experiments = (
            self._tables[m] for m in (models.ComparisonRun, models.Run, models.Experiment)
        )
        eligible = {
            run_id
            for batch in _in_batches(run_ids)
            for run_id in conn.execute(
                sa.select(runs.c.id)
                .select_from(runs.join(experiments, experiments.c.id == runs.c.experiment_id))
                .where(
                    runs.c.id.in_(batch),
                    experiments.c.project_id == project_id,
                    runs.c.deleted_at.is_(None),
                    experiments.c.deleted_at.is_(None),
                )
            ).scalars()
        }
        # Every member counts, a deleted one too: restoring it must not take the comparison past its limit.
        held = set(conn.execute(sa.select(members.c.run_id).where(members.c.page_id == page_id)).scalars())
        limit = ComparisonSettings().max_comparison_runs
        if len(held | eligible) > limit:
            msg = (
                f"A comparison holds at most {limit} runs: it has {len(held)}, "
                f"so {max(limit - len(held), 0)} more fit"
            )
            raise ValueError(msg)
        new = eligible - held
        for batch in _in_batches(new):
            conn.execute(
                self._insert_ignoring_conflicts(members).values(
                    [
                        sql.row_values(
                            models.NewComparisonRun(page_id=page_id, run_id=run_id, added_by=added_by),
                            exclude=frozenset({sql.ID_KEY}),
                        )
                        for run_id in batch
                    ]
                )
            )
        return len(new)

    def remove_comparison_runs(self, page_id: models.ViewId, run_ids: frozenset[models.RunId]) -> None:
        """Take `run_ids` out of a comparison."""
        members = self._tables[models.ComparisonRun]
        self._transaction(
            sa.delete(members).where(members.c.page_id == page_id, members.c.run_id.in_(batch))
            for batch in _in_batches(run_ids)
        )

    def _comparison_summaries(
        self,
        where: list[sa.ColumnElement[bool]],
        viewer_id: models.UserId,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[models.ComparisonSummary]:
        """The comparisons that `where` (over `Page`) keeps, the viewer's own first, then by name: a page of them, if `limit`."""
        pages, members, runs, experiments = (
            self._tables[m] for m in (models.Page, models.ComparisonRun, models.Run, models.Experiment)
        )
        users = self._tables[models.User]
        run_count = (
            sa.select(sa.func.count())
            .select_from(
                members.join(runs, runs.c.id == members.c.run_id).join(
                    experiments, experiments.c.id == runs.c.experiment_id
                )
            )
            .where(
                members.c.page_id == pages.c.id,
                runs.c.deleted_at.is_(None),
                experiments.c.deleted_at.is_(None),
                experiments.c.project_id == pages.c.project_id,
            )
            .scalar_subquery()
        )
        rows = self._execute(
            sa.select(
                pages.c.id,
                pages.c.name,
                pages.c.project_id,
                pages.c.owner_id,
                users.c.username,
                pages.c.shared,
                run_count,
            )
            .select_from(pages.join(users, users.c.id == pages.c.owner_id))
            .where(pages.c.project_id.is_not(None), pages.c.owner_id.is_not(None), *where)
            .order_by((pages.c.owner_id != viewer_id), pages.c.name, pages.c.id)
            .limit(limit)
            .offset(offset)
        )
        return [
            models.ComparisonSummary(
                id=id_,
                name=name,
                project_id=project_id,
                owner_id=owner_id,
                owner_name=owner_name,
                shared=shared,
                run_count=count,
            )
            for id_, name, project_id, owner_id, owner_name, shared, count in rows
        ]

    def list_comparisons(
        self, project_id: models.ProjectId, viewer_id: models.UserId
    ) -> list[models.ComparisonSummary]:
        """`viewer_id`'s own comparisons of a project, then anyone's shared ones, by name."""
        return self._comparison_summaries(self._visible_comparisons(project_id, viewer_id), viewer_id)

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
        """
        A page of the comparisons `list_comparisons` lists whose name or id matches, in its order, and how many did.

        `EDITABLE` lists every one the viewer sees, since anyone who can see one may change its runs here: who may is the
        authorizing store's to say.
        """
        pages = self._tables[models.Page]
        match which:
            case models.ComparisonFilter.VISIBLE | models.ComparisonFilter.EDITABLE:
                whose = list[sa.ColumnElement[bool]]()
            case models.ComparisonFilter.OWN:
                whose = [pages.c.owner_id == viewer_id]
        matching = [
            *self._visible_comparisons(project_id, viewer_id),
            *whose,
            *_name_matches(pages, name_contains),
        ]
        ((total,),) = self._execute(
            sa.select(sa.func.count())
            .select_from(pages)
            .where(pages.c.project_id.is_not(None), pages.c.owner_id.is_not(None), *matching)
        )
        return models.ComparisonList(
            total=total,
            comparisons=self._comparison_summaries(matching, viewer_id, limit=limit, offset=offset),
        )

    def search_comparisons_in(
        self,
        project_ids: Collection[models.ProjectId],
        viewer_id: models.UserId,
        *,
        name_contains: str,
        limit: int,
    ) -> list[models.ComparisonSummary]:
        """The first `limit` comparisons `viewer_id` may see of any of `project_ids` whose name or id matches."""
        if not project_ids:
            return []
        pages = self._tables[models.Page]
        matching = [
            pages.c.project_id.in_(sorted(project_ids)),
            *self._seen_by(viewer_id),
            *_name_matches(pages, name_contains),
        ]
        return self._comparison_summaries(matching, viewer_id, limit=limit)

    def _visible_comparisons(
        self, project_id: models.ProjectId, viewer_id: models.UserId
    ) -> list[sa.ColumnElement[bool]]:
        """What keeps a project's comparisons `viewer_id` may see: their own, and anyone's shared ones."""
        return [self._tables[models.Page].c.project_id == project_id, *self._seen_by(viewer_id)]

    def _seen_by(self, viewer_id: models.UserId) -> list[sa.ColumnElement[bool]]:
        """What keeps the comparisons `viewer_id` may see of a project they see: their own, and anyone's shared ones."""
        pages = self._tables[models.Page]
        return [sa.or_(pages.c.owner_id == viewer_id, pages.c.shared.is_(True))]

    def comparison_summary(self, page_id: models.ViewId) -> models.ComparisonSummary | None:
        """One comparison as `list_comparisons` lists it, or `None` if there is no such comparison."""
        found = self._comparison_summaries(
            [self._tables[models.Page].c.id == page_id], viewer_id=models.UserId(0)
        )
        return next(iter(found), None)

    def can_change_comparison_runs(self, page_id: models.ViewId) -> bool:
        """Whether a comparison's runs can be changed: here by anyone, for any comparison there is."""
        pages = self._tables[models.Page]
        return bool(
            self._execute(
                sa.select(pages.c.id).where(
                    pages.c.id == page_id, pages.c.project_id.is_not(None), pages.c.owner_id.is_not(None)
                )
            )
        )

    def get_view[D, C](
        self, page_type: type[models.Page[D, C]], view_id: models.ViewId
    ) -> models.Page[D, C] | None:
        """A named view by id, or `None` if there's no such view (a shared page's id doesn't count)."""
        pages = self._tables[models.Page]
        rows = self._fetch(
            page_type, sa.select(pages).where(pages.c.id == view_id, pages.c.owner_id.is_not(None))
        )
        return next(iter(rows), None)

    def list_views(
        self, experiment_id: models.ExperimentId, viewer_id: models.UserId
    ) -> list[models.ViewSummary]:
        """`viewer_id`'s own views of an experiment's page, plus anyone else's shared ones, by name."""
        pages = self._tables[models.Page]
        rows = self._execute(
            sa.select(pages.c.id, pages.c.name)
            .where(
                pages.c.experiment_id == experiment_id,
                sa.or_(pages.c.owner_id == viewer_id, pages.c.shared.is_(True)),
            )
            .order_by(pages.c.name, pages.c.id)
        )
        return [models.ViewSummary(id=view_id, name=name) for view_id, name in rows]

    def delete_view(self, view_id: models.ViewId, owner_id: models.UserId) -> None:
        """Delete one of `owner_id`'s views; anyone else's (or the shared page) is left alone."""
        pages = self._tables[models.Page]
        self._execute(sa.delete(pages).where(pages.c.id == view_id, pages.c.owner_id == owner_id))

    def add_comment(self, comment: models.NewComment) -> models.Comment:
        """Post a note to an experiment's thread."""
        self._ensure_not_deleted(models.Experiment, comment.experiment_id)
        (created,) = self._fetch(models.Comment, sql.insert(self._tables[models.Comment], comment))
        self._touch({comment.experiment_id}, _Touch.NOTES)
        return created

    def list_comments(self, experiment_id: models.ExperimentId) -> list[models.Comment]:
        """An experiment's notes, oldest first."""
        comments = self._tables[models.Comment]
        return self._fetch(
            models.Comment,
            sa.select(comments).where(comments.c.experiment_id == experiment_id).order_by(comments.c.id),
        )

    def delete_comment(self, comment_id: int, author_id: models.UserId) -> None:
        """Delete one of `author_id`'s own notes; anyone else's is left alone."""
        comments = self._tables[models.Comment]
        rows = self._execute(
            sa.delete(comments)
            .where(comments.c.id == comment_id, comments.c.author_id == author_id)
            .returning(comments.c.experiment_id)
        )
        for (experiment_id,) in rows:
            self._touch({experiment_id}, _Touch.NOTES)

    def pin_runs(
        self,
        pinned_by: models.UserId,
        run_ids: frozenset[models.RunId],
        color: models.PinColor = models.PinColor.PLAIN,
    ) -> None:
        """Pin `run_ids` for `pinned_by` in `color`, a run already pinned in it keeping its pin."""
        experiments = self._ensure_runs_not_deleted(set(run_ids))
        pins = self._tables[models.RunPin]
        now = pendulum.now(pendulum.UTC)
        self._transaction(
            self._insert_ignoring_conflicts(pins).values(
                [
                    sql.row_values(
                        models.NewRunPin(
                            run_id=run_id,
                            experiment_id=experiments[run_id],
                            pinned_by=pinned_by,
                            color=color,
                            pinned_at=now,
                        ),
                        exclude=frozenset({sql.ID_KEY}),
                    )
                    for run_id in batch
                ]
            )
            for batch in _in_batches(run_ids)
        )
        self._touch(set(experiments.values()), _Touch.VIEW)

    def unpin_runs(
        self, pinned_by: models.UserId, run_ids: frozenset[models.RunId], color: models.PinColor
    ) -> None:
        """Remove `pinned_by`'s pin of `color` from each of `run_ids`; anyone else's, and other colours', are left alone."""
        pins = self._tables[models.RunPin]
        self._transaction(
            sa.delete(pins).where(
                pins.c.pinned_by == pinned_by, pins.c.color == color, pins.c.run_id.in_(batch)
            )
            for batch in _in_batches(run_ids)
        )
        self._touch(set(self.run_experiments(run_ids).values()), _Touch.VIEW)

    def run_experiments(self, run_ids: frozenset[models.RunId]) -> dict[models.RunId, models.ExperimentId]:
        """The experiment each of `run_ids` is of, whether or not it is deleted; a run that does not exist is left out."""
        runs = self._tables[models.Run]
        return {
            run_id: experiment_id
            for batch in _in_batches(run_ids)
            for run_id, experiment_id in self._execute(
                sa.select(runs.c.id, runs.c.experiment_id).where(runs.c.id.in_(batch))
            )
        }

    def run_places(self, run_ids: frozenset[models.RunId]) -> dict[models.RunId, models.RunPlace]:
        """Where each of `run_ids` lives, with its project's row: one statement a batch of ids, as every logged batch asks."""
        r, e, p = (self._tables[m] for m in (models.Run, models.Experiment, models.Project))
        places: dict[models.RunId, models.RunPlace] = {}
        with self._begin(autocommit=True) as conn:
            for batch in _in_batches(run_ids):
                rows = conn.execute(
                    sa.select(r.c.id, r.c.experiment_id, *sql.prefixed(p, "project_"))
                    .join(e, e.c.id == r.c.experiment_id)
                    .join(p, p.c.id == e.c.project_id)
                    .where(
                        r.c.id.in_(batch),
                        r.c.deleted_at.is_(None),
                        e.c.deleted_at.is_(None),
                        p.c.deleted_at.is_(None),
                    )
                ).mappings()
                for row in rows:
                    project = sql.construct(models.Project, row, prefix="project_")
                    places[row["id"]] = models.RunPlace(row["experiment_id"], project)
        return places

    def _named_pins(self, statement: sa.Select[Any]) -> list[models.NamedPin]:
        """The pins `statement` selects (all of the table's columns, then `username`), each with who pinned it."""
        with self._begin() as conn:
            return [
                models.NamedPin(pin=sql.construct(models.RunPin, row), username=row["username"])
                for row in conn.execute(statement).mappings()
            ]

    def pins_of(
        self, experiment_id: models.ExperimentId, *, run_ids: frozenset[models.RunId] | None
    ) -> dict[models.RunId, list[models.NamedPin]]:
        """The pins on an experiment's (non-deleted) runs, by run, oldest first: only `run_ids`' if given."""
        pins, runs, users = (self._tables[m] for m in (models.RunPin, models.Run, models.User))
        found = self._named_pins(
            sa.select(pins, users.c.username)
            .join(runs, runs.c.id == pins.c.run_id)
            .join(users, users.c.id == pins.c.pinned_by)
            .where(
                pins.c.experiment_id == experiment_id,
                runs.c.deleted_at.is_(None),
                *_runs_among(pins.c.run_id, run_ids),
            )
            .order_by(pins.c.pinned_at, pins.c.id)
        )
        by_run: dict[models.RunId, list[models.NamedPin]] = {}
        for named in found:
            by_run.setdefault(named.pin.run_id, []).append(named)
        return by_run

    def _pins_of_project(
        self,
        project_id: models.ProjectId,
        colors: frozenset[models.PinColor] | None,
        pinned_by: frozenset[models.UserId] | None,
        experiment_id: models.ExperimentId | None,
        name_contains: str,
    ) -> tuple[sa.Join, list[sa.ColumnElement[bool]]]:
        """
        What the reads of a project's pins select from and keep.

        The project's (not deleted) experiments are read first, which are few, and the pins are asked for `IN` those ids,
        each found by `idx_RunPin_experiment`: never through the project's runs, whose number nothing bounds. The ids go
        into the statement as values and not as a join to `Experiment`, because a planner cannot know which experiments
        a join selects: it takes the average number of pins an experiment has, and a project whose experiments have few
        beside others that have many is then read by hashing every pin there is.
        """
        pins, runs, experiments = (self._tables[m] for m in (models.RunPin, models.Run, models.Experiment))
        in_project = [
            experiment
            for (experiment,) in self._execute(
                sa.select(experiments.c.id).where(
                    experiments.c.project_id == project_id, experiments.c.deleted_at.is_(None)
                )
            )
        ]
        return pins.join(runs, runs.c.id == pins.c.run_id), [
            pins.c.experiment_id.in_(in_project),
            runs.c.deleted_at.is_(None),
            *([pins.c.color.in_(colors)] if colors is not None else []),
            *([pins.c.pinned_by.in_(pinned_by)] if pinned_by is not None else []),
            *([pins.c.experiment_id == experiment_id] if experiment_id is not None else []),
            *_name_matches(runs, name_contains),
        ]

    def _pinned_run_page(  # noqa: PLR0913 -- the filters of the pinned-runs list, and its page
        self,
        project_id: models.ProjectId,
        colors: frozenset[models.PinColor] | None,
        pinned_by: frozenset[models.UserId] | None,
        experiment_id: models.ExperimentId | None,
        name_contains: str,
        limit: int,
        offset: int,
    ) -> tuple[int, list[models.RunId]]:
        """How many runs match the filters, and the ids of a page of them: each once, the one pinned last first."""
        pins = self._tables[models.RunPin]
        selected, conditions = self._pins_of_project(
            project_id, colors, pinned_by, experiment_id, name_contains
        )
        ((total,),) = self._execute(
            sa.select(sa.func.count(sa.distinct(pins.c.run_id))).select_from(selected).where(*conditions)
        )
        newest = sa.func.max(pins.c.pinned_at)
        rows = self._execute(
            sa.select(pins.c.run_id)
            .select_from(selected)
            .where(*conditions)
            .group_by(pins.c.run_id)
            .order_by(newest.desc(), pins.c.run_id.desc())
            .limit(limit)
            .offset(offset)
        )
        return total, [run_id for (run_id,) in rows]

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
        """A page of a project's pinned (non-deleted) runs, each once with every pin on it, the one pinned last first."""
        runs, experiments, pins, users = (
            self._tables[m] for m in (models.Run, models.Experiment, models.RunPin, models.User)
        )
        total, run_ids = self._pinned_run_page(
            project_id, colors, pinned_by, experiment_id, name_contains, limit, offset
        )
        run_rows = {
            run.id: run for run in self._fetch(models.Run, sa.select(runs).where(runs.c.id.in_(run_ids)))
        }
        experiment_rows = {
            experiment.id: experiment
            for experiment in self._fetch(
                models.Experiment,
                sa.select(experiments).where(
                    experiments.c.id.in_({run.experiment_id for run in run_rows.values()})
                ),
            )
        }
        pins_by_run: dict[models.RunId, list[models.NamedPin]] = {}
        for named in self._named_pins(
            sa.select(pins, users.c.username)
            .join(users, users.c.id == pins.c.pinned_by)
            .where(pins.c.run_id.in_(run_ids))
            .order_by(pins.c.pinned_at, pins.c.id)
        ):
            pins_by_run.setdefault(named.pin.run_id, []).append(named)
        return models.PinnedRuns(
            total=total,
            runs=[
                models.PinnedRun(
                    run=run_rows[run_id],
                    experiment=experiment_rows[run_rows[run_id].experiment_id],
                    pins=pins_by_run[run_id],
                )
                for run_id in run_ids
            ],
        )

    def pin_counts(self, project_id: models.ProjectId) -> dict[models.PinColor, int]:
        """How many of a project's (non-deleted) runs are pinned in each colour by anyone."""
        pins = self._tables[models.RunPin]
        selected, conditions = self._pins_of_project(project_id, None, None, None, "")
        rows = self._execute(
            sa.select(pins.c.color, sa.func.count(sa.distinct(pins.c.run_id)))
            .select_from(selected)
            .where(*conditions)
            .group_by(pins.c.color)
        )
        return {models.PinColor(color): count for color, count in rows}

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
        """The runs `list_pinned_runs` would list for these filters, the one pinned last first; at most `limit`."""
        return self._pinned_run_page(project_id, colors, pinned_by, experiment_id, name_contains, limit, 0)[1]

    def list_pinners(self, project_id: models.ProjectId) -> list[models.Pinner]:
        """Who has pinned a run of a project (not a deleted one), by username."""
        pins, users = self._tables[models.RunPin], self._tables[models.User]
        selected, conditions = self._pins_of_project(project_id, None, None, None, "")
        rows = self._execute(
            sa.select(users.c.id, users.c.username)
            .select_from(selected.join(users, users.c.id == pins.c.pinned_by))
            .where(*conditions)
            .distinct()
            .order_by(users.c.username, users.c.id)
        )
        return [models.Pinner(user_id=user_id, username=username) for user_id, username in rows]

    # -- Kept runs ------------------------------------------------------------------------------------

    def keep_runs(self, run_ids: frozenset[models.RunId], actor: models.User) -> None:
        """Keep `run_ids`, a run already kept staying kept by whoever kept it first."""
        experiments = self._ensure_runs_not_deleted(set(run_ids))
        runs = self._tables[models.Run]
        stamp = {"kept_at": pendulum.now(pendulum.UTC), "kept_by": actor.id}
        self._transaction(
            sa.update(runs).where(runs.c.id.in_(batch), runs.c.kept_at.is_(None)).values(stamp)
            for batch in _in_batches(run_ids)
        )
        self._touch(set(experiments.values()), _Touch.VIEW)

    def tag_runs(self, run_ids: frozenset[models.RunId], names: frozenset[str], actor: models.User) -> None:
        """
        Give each of `run_ids` each tag of `names` (normalized), a run that has one already keeping it.

        A tag is its project's: made there the first time a run of the project is given it. All in one transaction, each an
        `INSERT ... SELECT` from the runs: each tag into the runs' projects, then each run its tags; then the check that
        every run is there and not deleted, which rolls both back if not. Writes first: on SQLite a read first could not
        wait for another writer, and on Postgres the check after them holds the runs until the commit.
        """
        names = frozenset(models.normalize_tag(name) for name in names) - {""}
        runs, experiments, tags, run_tags = (
            self._tables[m] for m in (models.Run, models.Experiment, models.Tag, models.RunTag)
        )
        now = sa.literal(pendulum.now(pendulum.UTC), tags.c.created_at.type)
        of_runs = runs.join(experiments, experiments.c.id == runs.c.experiment_id)
        with self._begin() as conn:
            for batch in _in_batches(run_ids):
                for name in names:
                    conn.execute(
                        self._insert_ignoring_conflicts(tags).from_select(
                            ["project_id", "name", "created_at"],
                            sa.select(experiments.c.project_id, sa.literal(name), now)
                            .select_from(of_runs)
                            .where(runs.c.id.in_(batch))
                            .distinct(),
                        )
                    )
                conn.execute(
                    self._insert_ignoring_conflicts(run_tags).from_select(
                        ["run_id", "tag_id", "experiment_id", "tagged_by", "tagged_at"],
                        sa.select(runs.c.id, tags.c.id, runs.c.experiment_id, sa.literal(actor.id), now)
                        .select_from(of_runs.join(tags, tags.c.project_id == experiments.c.project_id))
                        .where(runs.c.id.in_(batch), tags.c.name.in_(names)),
                    )
                )
            touched = self._ensure_runs_not_deleted(set(run_ids), on=conn)
        self._touch(set(touched.values()), _Touch.VIEW)

    def untag_runs(self, run_ids: frozenset[models.RunId], names: frozenset[str]) -> None:
        """Take the tags of `names` (normalized) off `run_ids`; a tag no run has any more stays its project's, unlisted."""
        names = frozenset(models.normalize_tag(name) for name in names)
        tags, run_tags = self._tables[models.Tag], self._tables[models.RunTag]
        named = sa.select(tags.c.id).where(tags.c.name.in_(names))
        self._transaction(
            sa.delete(run_tags).where(run_tags.c.run_id.in_(batch), run_tags.c.tag_id.in_(named))
            for batch in _in_batches(run_ids)
        )
        self._touch(set(self.run_experiments(run_ids).values()), _Touch.VIEW)

    def run_tags(self, run_ids: frozenset[models.RunId]) -> dict[models.RunId, list[str]]:
        """Each of `run_ids`' tags, by name in order; a run with none is left out. Found by the unique `(run_id, tag_id)`."""
        tags, run_tags = self._tables[models.Tag], self._tables[models.RunTag]
        found: dict[models.RunId, list[str]] = {}
        for batch in _in_batches(run_ids):
            for run, name in self._execute(
                sa.select(run_tags.c.run_id, tags.c.name)
                .join(tags, tags.c.id == run_tags.c.tag_id)
                .where(run_tags.c.run_id.in_(batch))
                .order_by(tags.c.name)
            ):
                found.setdefault(run, []).append(name)
        return found

    def search_tags(self, project_id: models.ProjectId, *, search: str = "", limit: int) -> list[str]:
        """A project's tags with `search` in their name, in order, at most `limit`: found by the unique `(project_id, name)`."""
        tags = self._tables[models.Tag]
        needle = models.normalize_tag(search)
        matched = (
            [tags.c.name.contains(needle, autoescape=True)] if needle else list[sa.ColumnElement[bool]]()
        )
        return [
            name
            for (name,) in self._execute(
                sa.select(tags.c.name)
                .where(tags.c.project_id == project_id, *matched)
                .order_by(tags.c.name)
                .limit(limit)
            )
        ]

    def release_runs(
        self,
        run_ids: frozenset[models.RunId],
        actor: models.User,  # noqa: ARG002 -- part of the `DataStore` contract; enforced by `AuthorizingDataStore`
    ) -> None:
        """Stop keeping `run_ids`."""
        runs = self._tables[models.Run]
        self._transaction(
            sa.update(runs).where(runs.c.id.in_(batch)).values(kept_at=None, kept_by=None)
            for batch in _in_batches(run_ids)
        )
        self._touch(set(self.run_experiments(run_ids).values()), _Touch.VIEW)

    def kept_runs(
        self, experiment_id: models.ExperimentId, *, run_ids: frozenset[models.RunId] | None
    ) -> frozenset[models.RunId]:
        """Which of an experiment's (non-deleted) runs are kept, of `run_ids` if given: found by `idx_Run_kept`."""
        runs = self._tables[models.Run]
        return frozenset(
            run_id
            for (run_id,) in self._execute(
                sa.select(runs.c.id).where(
                    *_live_runs(runs, experiment_id),
                    runs.c.kept_at.is_not(None),
                    *_runs_among(runs.c.id, run_ids),
                )
            )
        )

    # -- Plugins' scoped settings ---------------------------------------------------------------------

    def get_scoped_settings(self, key: str, project_id: models.ProjectId) -> models.ScopedSettings:
        """A project's setting `key`, and each of its live experiments' own: a row a scope, found by its unique index."""
        settings, experiments = self._tables[models.ScopedSetting], self._tables[models.Experiment]
        live = sa.select(experiments.c.id).where(
            experiments.c.project_id == project_id, experiments.c.deleted_at.is_(None)
        )
        rows = self._fetch(
            models.ScopedSetting,
            sa.select(settings).where(
                settings.c.key == key,
                settings.c.project_id == project_id,
                sa.or_(settings.c.experiment_id.is_(None), settings.c.experiment_id.in_(live)),
            ),
        )
        return _scopes(rows)

    def all_scoped_settings(self, key: str) -> dict[models.ProjectId, models.ScopedSettings]:
        """Setting `key` of every project that has it or any of its experiments does (live ones only): one statement."""
        settings, projects, experiments = (
            self._tables[models.ScopedSetting],
            self._tables[models.Project],
            self._tables[models.Experiment],
        )
        rows = self._fetch(
            models.ScopedSetting,
            sa.select(settings)
            .join(projects, projects.c.id == settings.c.project_id)
            .outerjoin(experiments, experiments.c.id == settings.c.experiment_id)
            .where(
                settings.c.key == key,
                projects.c.deleted_at.is_(None),
                sa.or_(settings.c.experiment_id.is_(None), experiments.c.deleted_at.is_(None)),
            ),
        )
        by_project: dict[models.ProjectId, list[models.ScopedSetting]] = {}
        for row in rows:
            by_project.setdefault(row.project_id, []).append(row)
        return {project_id: _scopes(found) for project_id, found in by_project.items()}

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
        """
        Replace (or with `None`, delete) one scope's setting `key`, in one transaction: the scope's row, or none.

        With an `expected`, the scope's row is locked and must still be that one (by its `updated_at`), or absent for `None`.
        """
        if experiment_id is not None:
            experiment = self.get_experiment(experiment_id)
            if experiment is None or experiment.project_id != project_id:
                msg = f"Experiment {experiment_id} is not an experiment of project {project_id}"
                raise ValueError(msg)
        else:
            self._ensure_not_deleted(models.Project, project_id)
        settings = self._tables[models.ScopedSetting]
        in_scope = (
            settings.c.experiment_id.is_(None)
            if experiment_id is None
            else settings.c.experiment_id == experiment_id
        )
        conflict = models.SettingConflictError(
            f"Setting {key} of project {project_id} changed since it was read"
        )
        with self._begin() as conn:
            if not isinstance(expected, models.Overwrite):
                held = conn.execute(
                    sa.select(settings.c.updated_at)
                    .where(settings.c.key == key, settings.c.project_id == project_id, in_scope)
                    .with_for_update()
                ).scalar_one_or_none()
                if held != (expected.updated_at if expected is not None else None):
                    raise conflict
            if value is None:
                conn.execute(
                    sa.delete(settings).where(
                        settings.c.key == key, settings.c.project_id == project_id, in_scope
                    )
                )
                return None
            # An upsert, in two statements: of two writers to one scope at once, the one whose insert finds the row there
            # skips it, and both update, the last to commit winning, never a unique violation for either.
            new = models.NewScopedSetting(
                key=key, project_id=project_id, experiment_id=experiment_id, value=value, updated_by=actor.id
            )
            inserted = conn.execute(self._insert_ignoring_conflicts(settings).values(sql.row_values(new)))
            if (
                expected is None and inserted.rowcount == 0
            ):  # there was no row to lock: another writer's insert won
                raise conflict
            row = (
                conn.execute(
                    sa.update(settings)
                    .where(settings.c.key == key, settings.c.project_id == project_id, in_scope)
                    .values(
                        {
                            settings.c.value: value,
                            settings.c.updated_by: actor.id,
                            settings.c.updated_at: new.updated_at,
                        }
                    )
                    .returning(settings)
                )
                .mappings()
                .one()
            )
        return sql.construct(models.ScopedSetting, row)

    def scoped_setting_keys(self) -> dict[str, int]:
        """A count by key: a scan, of a table of a row a plugin setting a project or experiment has."""
        settings = self._tables[models.ScopedSetting]
        return dict(self._execute(sa.select(settings.c.key, sa.func.count()).group_by(settings.c.key)))

    def drop_scoped_settings(self, key: str) -> int:
        settings = self._tables[models.ScopedSetting]
        return len(self._execute(sa.delete(settings).where(settings.c.key == key).returning(settings.c.id)))

    def get_users(
        self,
        user_ids: Collection[models.UserId] | None = None,
        *,
        name_contains: str = "",
        limit: int | None = None,
    ) -> list[models.User]:
        """Users, by username: only `user_ids` (every person, for `None`), only a name with `name_contains` in it, the first `limit`."""
        users = self._tables[models.User]
        searched = name_contains.strip().lower()
        named: list[sa.ColumnElement[bool]] = (
            [sa.func.lower(users.c.username).contains(searched, autoescape=True)] if searched else []
        )
        # One statement for every user, or one for each batch of the ids asked for: the database's order, if one is enough.
        wheres = (
            [[*named, users.c.issuer != models.SYSTEM_ISSUER]]
            if user_ids is None
            else [[*named, users.c.id.in_(batch)] for batch in _in_batches(user_ids)]
        )
        found = [
            user
            for where in wheres
            for user in self._fetch(
                models.User, sa.select(users).where(*where).order_by(users.c.username).limit(limit)
            )
        ]
        return found if len(wheres) <= 1 else sorted(found, key=lambda user: user.username)[:limit]

    def update_page[D, C](self, page: models.Page[D, C]) -> models.Page[D, C]:
        pages = self._tables[models.Page]
        stored = self._execute(
            sa.select(*(pages.c[field] for field in PAGE_SCOPE_FIELDS)).where(pages.c.id == page.id)
        )
        scope = page.model_dump(include=set(PAGE_SCOPE_FIELDS))
        if stored and tuple(stored[0]) != tuple(scope[field] for field in PAGE_SCOPE_FIELDS):
            msg = "A page's scope cannot change"
            raise ValueError(msg)
        (updated,) = self._fetch(type(page), sql.update(pages, page))
        return updated

    def log_artifact_refs(self, artifacts: Iterable[models.Artifact]) -> None:
        artifacts = list(artifacts)
        self._insert_into([(models.Artifact, artifacts)], live_runs={a.run_id for a in artifacts})
        self._touch(
            {a.experiment_id for a in artifacts},
            _Touch.ACTIVITY,
            seen={a.run_id for a in artifacts},
            wrote={
                SeriesKind.ARTIFACTS: _last_steps(
                    ((a.run_id, a.experiment_id, a.key), a.step) for a in artifacts if a.step is not None
                )
            },
        )

    def artifacts_awaiting_thumbnails(self, *, limit: int) -> list[models.Artifact]:
        """
        At most `limit` artifacts not looked at for a thumbnail yet (`has_thumbnail` `NULL`), the oldest first.

        Found by `idx_Artifact_thumbnail_pending`, which holds only those: once the backfill is done, nothing.
        """
        artifacts = self._tables[models.Artifact]
        return self._fetch(
            models.Artifact,
            sa.select(artifacts)
            .where(artifacts.c.has_thumbnail.is_(None))
            .order_by(artifacts.c.id)
            .limit(limit),
        )

    def set_thumbnails(self, has_thumbnail: Mapping[int, bool]) -> None:
        """Record, by artifact id, whether each has a thumbnail now: a statement for those that do, one for the rest."""
        artifacts = self._tables[models.Artifact]
        self._transaction(
            sa.update(artifacts).where(artifacts.c.id.in_(batch)).values(has_thumbnail=made)
            for made in (True, False)
            for batch in _in_batches({artifact for artifact, has in has_thumbnail.items() if has is made})
        )

    def count_artifacts_by_ref(self, ref: str) -> int:
        a = self._tables[models.Artifact]
        ((count,),) = self._execute(sa.select(sa.func.count()).select_from(a).where(a.c.ref == ref))
        return count

    def get_artifact(self, artifact_id: int) -> models.Artifact | None:
        """Get one (non-deleted) artifact by id, or `None` if it doesn't exist (or has been deleted)."""
        return next(iter(self._by_id(models.Artifact, artifact_id)), None)

    def fetch_artifacts(
        self,
        experiment_id: models.ExperimentId,
        *,
        keys: frozenset[str] | None = None,
        key_prefixes: frozenset[str] = frozenset(),
        run_ids: frozenset[models.RunId] | None,
        steps: models.StepRange | frozenset[int] | None = None,
    ) -> Iterator[models.Artifact]:
        """
        An experiment's (non-deleted) artifact metadata, not bytes.

        Only the artifacts under `keys` and under any key starting with one of `key_prefixes`, if either
        is given -- `keys=None` with no prefixes means every artifact. Only those logged at `steps` (a range, or the
        steps of a set), if given.
        """
        a = self._tables[models.Artifact]
        match steps:
            case None:
                step_filter: list[sa.ColumnElement[bool]] = []
            case models.StepRange(first=first, last=last):
                step_filter = [a.c.step.between(first, last)]
            case frozenset():
                step_filter = [a.c.step.in_(sorted(steps))]
        return iter(
            self._fetch(
                models.Artifact,
                sa.select(a)
                .where(
                    a.c.experiment_id == experiment_id,
                    a.c.deleted_at.is_(None),
                    *_runs_among(a.c.run_id, run_ids),
                    *(
                        [_under(a, experiment_id, keys or frozenset(), key_prefixes, self._engine.dialect)]
                        if keys is not None or key_prefixes
                        else []
                    ),
                    *step_filter,
                )
                .order_by(a.c.run_id, a.c.step),
                no_validate=True,
            )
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
        """
        A page of one run's artifacts under `key`: those logged at a step by `(step, id)`, then those logged at none by id.

        Each half is sought by `(experiment_id, key, run_id, step)`, and a page that ends the first goes on into the second.
        `after` names the last artifact of the page before, its step `None` if it was logged at none.
        """
        table = self._tables[models.Artifact]
        series = self._series(table, experiment_id, run_id=run_id, key=key).where(
            table.c.deleted_at.is_(None)
        )
        # Where the second half starts: from its first artifact, unless the page before ended in it.
        found: list[models.Artifact] = []
        unstepped_after = 0
        match after:
            case (None, int() as row):
                unstepped_after = row
            case None:
                found = self._stepped_artifacts(series, table, None, limit)
            case (int() as step, int() as row):
                found = self._stepped_artifacts(series, table, (step, row), limit)
        if len(found) == limit:
            return found
        unstepped = series.where(table.c.step.is_(None), table.c.id > unstepped_after)
        return found + self._fetch(
            models.Artifact, unstepped.order_by(table.c.id).limit(limit - len(found)), no_validate=True
        )

    def _stepped_artifacts(
        self, series: sa.Select[Any], table: sa.Table, after: tuple[int, int] | None, limit: int
    ) -> list[models.Artifact]:
        """The first half of `artifact_series`: a page of the series' artifacts logged at a step, after `(step, id)`."""
        stepped = series.where(table.c.step.is_not(None), *_after_step(table, after))
        return self._fetch(
            models.Artifact, stepped.order_by(table.c.step, table.c.id).limit(limit), no_validate=True
        )

    def fetch_artifacts_at(
        self, experiment_id: models.ExperimentId, reads: Sequence[models.ArtifactRead]
    ) -> list[list[models.Artifact]]:
        """
        For each of `reads`, the (non-deleted) artifacts under its keys and prefixes at the steps it names of each run.

        One statement for all of them (or one for each `_STEPS_AT_ONCE`), that seeks each key of a read at
        each run's own steps.
        """
        found: list[list[models.Artifact]] = [[] for _ in reads]
        named = [(at, key) for at, read in enumerate(reads) for key in read.keys]
        families = [(at, prefix) for at, read in enumerate(reads) for prefix in read.key_prefixes]
        if not named and not families:
            return found
        a, dialect = self._tables[models.Artifact], self._engine.dialect
        in_read = ("read", sa.Integer)
        keyed: list[sa.Select[Any, Any]] = []
        if named:
            listed = _named(named, [in_read, ("key", sa.String)], "named", dialect)
            keyed.append(sa.select(listed.c.read, listed.c.key))
        if families:
            family = _named(families, [in_read, ("prefix", sa.String)], "family", dialect)
            logged = _distinct_keys(a, experiment_id)
            under = _starts_with(logged.c.key, family.c.prefix)
            keyed.append(sa.select(family.c.read, logged.c.key).join(logged, under))
        keys = sa.union(*keyed).subquery("keys")

        def at_steps(wanted: Collection[tuple[int, models.RunId, int]]) -> sa.Select[*tuple[Any, ...]]:
            """What reads those at the steps `wanted`: each a read's, a run's and the step."""
            columns = [in_read, ("run_id", sa.Integer), ("step", sa.Integer)]
            steps = _named(wanted, columns, "steps", dialect)
            runs = sa.select(steps.c.read, steps.c.run_id).distinct().subquery("runs")
            first, last = (
                sa.select(a.c.step)
                .where(*_series(a, experiment_id, keys.c.key, runs.c.run_id), *_at_a_step(a))
                .order_by(order)
                .limit(1)
                .correlate(keys, runs)
                .scalar_subquery()
                for order in (a.c.step.asc(), a.c.step.desc())
            )
            # A key is sought only between its ends in a run, as files named after their step are a key each.
            # `OFFSET 0` keeps the ends from being folded into the join, which would find them again for each
            # step.
            series = (
                sa.select(keys.c.read, keys.c.key, runs.c.run_id, first.label("first"), last.label("last"))
                .join(runs, runs.c.read == keys.c.read)
                .offset(0)
                .subquery("series")
            )
            within = sa.and_(
                steps.c.read == series.c.read,
                steps.c.run_id == series.c.run_id,
                steps.c.step.between(series.c.first, series.c.last),
            )
            logged_at = sa.and_(
                *_series(a, experiment_id, series.c.key, series.c.run_id), a.c.step == steps.c.step
            )
            return (
                sa.select(series.c.read, *a.c)
                .select_from(series.join(steps, within).join(a, logged_at))
                .where(a.c.deleted_at.is_(None))
                .order_by(a.c.run_id, a.c.step, a.c.id)
            )

        # In order, for what several statements find to be in it too.
        wanted = (
            (at, run_id, step)
            for at, read in enumerate(reads)
            for run_id, steps in sorted(read.steps.items())
            for step in sorted(steps)
        )
        with self._begin(autocommit=True) as conn:
            for some in itertools.batched(wanted, _STEPS_AT_ONCE):
                for row in conn.execute(at_steps(some), execution_options=_UNCACHED).mappings():
                    found[row["read"]].append(sql.construct(models.Artifact, row, no_validate=True))
        return found

    def artifact_steps(
        self,
        experiment_id: models.ExperimentId,
        *,
        keys: frozenset[str],
        run_ids: frozenset[models.RunId] | None,
    ) -> dict[str, dict[models.RunId, list[int]]]:
        """The steps each run logged a (non-deleted) artifact at under each of `keys`, in order: none of their metadata."""
        logged: dict[str, dict[models.RunId, list[int]]] = {key: {} for key in keys}
        if not keys:
            return logged
        a = self._tables[models.Artifact]
        rows = self._execute(
            sa.select(a.c.key, a.c.run_id, a.c.step)
            .distinct()
            .where(
                a.c.experiment_id == experiment_id,
                a.c.key.in_(keys),
                a.c.deleted_at.is_(None),
                *_runs_among(a.c.run_id, run_ids),
            )
            # Not by key, which is text to sort: each key's steps are put together below.
            .order_by(a.c.run_id, a.c.step)
        )
        for key, run_id, step in rows:
            logged[key].setdefault(run_id, []).append(step)
        return logged

    def artifact_ends(
        self,
        experiment_id: models.ExperimentId,
        *,
        keys: frozenset[str] = frozenset(),
        key_prefixes: frozenset[str] = frozenset(),
        run_ids: frozenset[models.RunId] | None,
    ) -> dict[tuple[models.RunId, str], models.StepRange]:
        """The first and last step each live run logged a (non-deleted) artifact at, by run and key, by a probe for each."""
        if not keys and not key_prefixes:
            return {}
        a, r = self._tables[models.Artifact], self._tables[models.Run]
        named = _keys_under(a, experiment_id, keys, key_prefixes, self._engine.dialect)
        first, last = (
            sa.select(a.c.step)
            .where(*_series(a, experiment_id, named.c.key, r.c.id), a.c.deleted_at.is_(None), *_at_a_step(a))
            .order_by(order)
            .limit(1)
            .correlate(named, r)
            .scalar_subquery()
            for order in (a.c.step.asc(), a.c.step.desc())
        )
        rows = self._execute(
            sa.select(r.c.id, named.c.key, first, last)
            .select_from(named.join(r, sa.true()))
            .where(*_live_runs(r, experiment_id), *_runs_among(r.c.id, run_ids)),
            uncached=True,
        )
        return {
            (run_id, key): models.StepRange(first, last)
            for run_id, key, first, last in rows
            if first is not None
        }

    def artifact_family_marks(
        self,
        experiment_id: models.ExperimentId,
        key_prefixes: frozenset[str],
        *,
        run_ids: frozenset[models.RunId] | None,
    ) -> dict[str, list[FamilyMark]]:
        """
        What each live run logged under each prefix: how many, and the highest id.

        One count for all of them.
        """
        marks: dict[str, list[FamilyMark]] = {prefix: [] for prefix in key_prefixes}
        if not marks:
            return marks
        a, r = self._tables[models.Artifact], self._tables[models.Run]
        family = _named(
            [(prefix,) for prefix in marks], [("prefix", sa.String)], "family", self._engine.dialect
        )
        keys = _distinct_keys(a, experiment_id)
        logged = (
            sa.select(
                family.c.prefix,
                a.c.run_id,
                sa.func.count().label("logged"),
                sa.func.max(a.c.id).label("newest"),
            )
            .select_from(
                family.join(keys, _starts_with(keys.c.key, family.c.prefix)).join(
                    a, sa.and_(a.c.experiment_id == experiment_id, a.c.key == keys.c.key)
                )
            )
            .where(*_runs_among(a.c.run_id, run_ids))
            .group_by(family.c.prefix, a.c.run_id)
            .subquery("logged")
        )
        rows = self._execute(
            sa.select(logged.c.prefix, r.c.id, logged.c.logged, logged.c.newest, r.c.rewrites)
            .join(logged, logged.c.run_id == r.c.id)
            .where(*_live_runs(r, experiment_id)),
            uncached=True,
        )
        for prefix, *mark in rows:
            marks[prefix].append(FamilyMark._make(mark))
        return marks

    def summarize_artifact_keys(self, experiment_id: models.ExperimentId) -> list[models.Artifact]:
        """An experiment's latest (non-deleted) artifact under each key, sorted by key -- not every artifact logged under it."""
        a = self._tables[models.Artifact]
        keys = _distinct_keys(a, experiment_id)
        latest = (
            sa.select(a.c.id)
            .where(a.c.experiment_id == experiment_id, a.c.key == keys.c.key, a.c.deleted_at.is_(None))
            .order_by(a.c.run_id.desc(), a.c.step.desc(), a.c.id.desc())
            .limit(1)
            .correlate(keys)
            .scalar_subquery()
        )
        # Two statements, not a join of the rows to their ids: Postgres plans that join as a scan of the whole table.
        ids = [
            id_
            for (id_,) in self._execute(sa.select(latest).where(keys.c.key.is_not(None)))
            if id_ is not None
        ]
        return self._fetch(
            models.Artifact, sa.select(a).where(a.c.id.in_(ids)).order_by(a.c.key), no_validate=True
        )

    # -- Soft-delete / restore / purge -----------------------------------------------------------
    #
    # Only Project, Experiment, Run, and Artifact carry `deleted_at`/`deleted_by` -- metrics and
    # hyperparameters have no delete column of their own and are hidden transitively via a join
    # against their run (see `fetch_metrics`/`fetch_hyperparams`), since a run under a deleted
    # experiment/project is always itself soft-deleted by the same cascade.

    def _cascade(
        self, root: type[BaseModel], entity_id: int, *, within: frozenset[type[BaseModel]] | None = None
    ) -> list[tuple[sa.Table, sa.ColumnElement[bool]]]:
        """
        Every table `_cascade_targets` finds under `root`, paired with a predicate selecting its rows under `entity_id`.

        Each predicate nests one `IN (SELECT id ...)` per ownership edge on the way down, e.g. an
        artifact under a project: `run_id IN (SELECT id FROM Run WHERE experiment_id IN (SELECT id
        FROM Experiment WHERE project_id = :id))`.
        """
        results: list[tuple[sa.Table, sa.ColumnElement[bool]]] = []
        for path in _cascade_targets(root, within=within):
            top, top_column = path[0]
            where = self._tables[top].c[top_column] == entity_id
            for (parent, _), (child, column) in itertools.pairwise(path):
                where = self._tables[child].c[column].in_(sa.select(self._tables[parent].c.id).where(where))
            results.append((self._tables[path[-1][0]], where))
        return results

    def _cascade_counts(
        self,
        cascade: list[tuple[sa.Table, sa.ColumnElement[bool]]],
        extra: Callable[[sa.Table], sa.ColumnElement[bool]] = lambda _: sa.true(),
    ) -> dict[str, int]:
        """How many rows each cascade target has matching its predicate (and `extra`), for the audit log."""
        # A table several paths lead to (a comparison's runs are owned by its page *and* by their run) is counted once,
        # over the rows any of them selects.
        paths: dict[sa.Table, list[sa.ColumnElement[bool]]] = {}
        for table, where in cascade:
            paths.setdefault(table, []).append(where)
        details: dict[str, int] = {}
        for table, wheres in paths.items():
            ((count,),) = self._execute(
                sa.select(sa.func.count()).select_from(table).where(sa.or_(*wheres), extra(table))
            )
            details[table.name] = details.get(table.name, 0) + cast("int", count)
        return details

    def _audit_log_insert(
        self,
        actor_id: models.UserId,
        action: models.AuditAction,
        entity_type: models.EntityType,
        details_by_entity: Mapping[int, dict[str, int]],
    ) -> sa.Insert:
        """The `INSERT` of one audit log row for each entity of `details_by_entity`, to fold into a bigger transaction."""
        return sa.insert(self._tables[models.AuditLogEntry]).values(
            [
                sql.row_values(
                    models.NewAuditLogEntry(
                        user_id=actor_id,
                        action=action,
                        entity_type=entity_type,
                        entity_id=entity_id,
                        details=json.dumps(details),
                    ),
                    exclude=frozenset({sql.ID_KEY}),
                )
                for entity_id, details in details_by_entity.items()
            ]
        )

    def _mark_deleted(
        self,
        model: type[BaseModel],
        entity_id: int,
        actor: models.User,
        *,
        entity_type: models.EntityType,
        action: Literal[models.AuditAction.SOFT_DELETE, models.AuditAction.RESTORE],
    ) -> None:
        """
        Soft-delete one row (or restore it), cascading to every table `_cascade_targets` finds owned by it.

        Cascade is restricted to `SOFT_DELETABLE`, since only those tables have `deleted_at`. A delete touches only rows
        not already deleted, so a child soft-deleted earlier on its own keeps its original `deleted_at`. A restore
        touches only rows deleted at the exact instant the root was (stamped once, across a whole delete cascade), so a
        child deleted on its own at another time stays deleted. The root changes only if it is as its `deleted_at` was
        read, in the same transaction as the cascade and its audit row: a purge (or another restore) that got there
        between leaves nothing changed, and raises. Scope enforcement isn't this module's job -- see
        `AuthorizingDataStore` (`_authorization.py`), which every request reaches any `DataStore` (this one included)
        through.
        """
        match action:
            case models.AuditAction.SOFT_DELETE:
                stamp: datetime | None = None
                values: dict[str, Any] = {"deleted_at": pendulum.now(pendulum.UTC), "deleted_by": actor.id}
            case models.AuditAction.RESTORE:
                if (stamp := self._fetch_deleted_at(model, entity_id)) is None:
                    msg = f"{model.__name__} {entity_id} is not deleted"
                    raise ValueError(msg)
                values = {"deleted_at": None, "deleted_by": None}

        def as_it_was(table: sa.Table) -> sa.ColumnElement[bool]:
            return table.c.deleted_at.is_(None) if stamp is None else table.c.deleted_at == stamp

        table = self._tables[model]
        cascade = self._cascade(model, entity_id, within=SOFT_DELETABLE)
        # Counted *before* the change (same predicate) so the audit row, written in the same transaction, can record
        # cascade counts without needing the UPDATEs' own row counts.
        details = self._cascade_counts(cascade, as_it_was)
        with self._begin() as conn:
            if not conn.execute(
                sa.update(table)
                .where(table.c.id == entity_id, as_it_was(table))
                .values(values)
                .returning(table.c.id)
            ).all():
                was = "is already deleted" if stamp is None else "was purged or restored meanwhile"
                msg = f"{model.__name__} {entity_id} does not exist or {was}"
                raise ValueError(msg)
            for child, where in cascade:
                conn.execute(sa.update(child).where(where, as_it_was(child)).values(values))
            if (
                model is models.Artifact
            ):  # its run stays, so nothing else says that what it logged has changed
                runs = self._tables[models.Run]
                own = sa.select(table.c.run_id).where(table.c.id == entity_id).scalar_subquery()
                conn.execute(sa.update(runs).where(runs.c.id == own).values(rewrites=runs.c.rewrites + 1))
            conn.execute(self._audit_log_insert(actor.id, action, entity_type, {entity_id: details}))

    def _drain_big_tables(
        self,
        root: sa.Table,
        entity_id: int,
        cascade: list[tuple[sa.Table, sa.ColumnElement[bool]]],
        actor_id: models.UserId,
        pace: models.Pace,
    ) -> None:
        """
        Delete what a purge is about to cascade over in the tables that can hold millions of rows, a chunk at a time.

        Those are a run's metrics, histograms and artifacts. A purge that deleted a very large run in one statement held the
        database for as long as the run was big: a minute, for twenty million metrics, in which SQLite refused every other
        writer. Here a chunk is `_PURGE_CHUNK` rows in a transaction of its own, entered through `pace`, so that the database
        is free between them. A chunk of artifacts queues its blobs' deletions in the same transaction, so a blob is neither
        forgotten nor queued twice if the purge stops and goes on later. The root goes last, and a chunk deletes only while it
        is still in the Trash: one restored meanwhile is left alone.
        """
        still_trashed = sa.exists().where(root.c.id == entity_id, root.c.deleted_at.is_not(None))
        big = {
            self._tables[model]
            for model in (
                models.UnderlyingMetricTableEntry,
                models.UnderlyingHistogramTableEntry,
                models.Artifact,
            )
        }
        paths: dict[sa.Table, list[sa.ColumnElement[bool]]] = {}
        for table, where in cascade:
            if table in big:
                paths.setdefault(table, []).append(where)
        for table, wheres in paths.items():
            chunk = sa.and_(sa.or_(*wheres), still_trashed)
            drained = True
            while drained:
                with pace():
                    drained = self._delete_chunk(table, chunk, actor_id)

    def _delete_chunk(self, table: sa.Table, where: sa.ColumnElement[bool], actor_id: models.UserId) -> bool:
        """Delete up to a chunk of `table`'s rows matching `where` (and queue their blobs', for artifacts): whether any."""
        is_artifact = table is self._tables[models.Artifact]
        chosen = (
            sa.select(table.c.id).where(where).limit(_PURGE_ARTIFACT_CHUNK if is_artifact else _PURGE_CHUNK)
        )
        deleting = sa.delete(table).where(table.c.id.in_(chosen))
        with self._begin() as conn:
            if not is_artifact:
                return conn.execute(deleting).rowcount > 0
            # The delete is the transaction's first statement, and says which blobs to queue: a read that came first and
            # then wrote could not wait for a lock another writer holds, as SQLite fails it at once ("database is locked").
            gone = conn.execute(deleting.returning(table.c.id, table.c.ref)).all()
            for batch in itertools.batched(gone, _IN_BATCH):
                conn.execute(
                    self._insert_ignoring_conflicts(self._tables[WorkItem]).values(
                        [
                            sql.row_values(blob_deletion(artifact_id, ref, requested_by=actor_id))
                            for artifact_id, ref in batch
                        ]
                    )
                )
            return bool(gone)

    def _purge(
        self,
        model: type[BaseModel],
        entity_id: int,
        actor: models.User,
        *,
        entity_type: models.EntityType,
        pace: models.Pace | None = None,
    ) -> None:
        """
        Permanently delete one already-soft-deleted row.

        The database's `ON DELETE CASCADE` (see `FOREIGN_KEYS`/`ForeignKeyKind.OWNERSHIP`) handles
        removing every dependent row natively -- no per-table `DELETE` statements to enumerate here.
        The one irreversible action in this module -- everything else (soft-delete, restore) can be
        undone. Cascade counts for the audit log are computed with `_cascade_targets`'s *full*
        (unfiltered) graph, since purge reaches metrics/hyperparams/pages too, not just the
        soft-deletable entities -- and (unlike soft-delete/restore) counts matching rows regardless
        of their own `deleted_at`, since purging a project removes everything under it either way.

        Every artifact blob about to be orphaned by the cascade gets one work item (`blob_deletion`), in
        the same transaction as the delete, so a background worker can clean up the underlying
        `ArtifactStore` blobs afterward without risking losing track of one if the process dies
        right after this commits. The artifact rows' `ref`s -- the blob locations -- have to be read
        *before* that delete, since the cascade removes them without any Python code seeing them.
        Scope enforcement isn't this module's job -- see `AuthorizingDataStore`.

        Purging what is purged already (a second click, another process) does nothing (#429): an entity that is gone is
        what a purge was asked for, and only the purge that deletes its row records it and queues its blobs.
        """
        table = self._tables[model]
        rows = self._execute(sa.select(table.c.deleted_at).where(table.c.id == entity_id))
        if not rows:
            return
        if rows[0][0] is None:
            msg = f"{model.__name__} {entity_id} must be soft-deleted before it can be purged"
            raise models.NotInTrashError(msg)

        cascade = self._cascade(model, entity_id)
        details = self._cascade_counts(cascade)
        self._drain_big_tables(table, entity_id, cascade, actor.id, pace or nullcontext)

        artifacts = self._tables[models.Artifact]
        artifact_where = (
            artifacts.c.id == entity_id
            if model is models.Artifact
            else next((where for child, where in cascade if child is artifacts), sa.false())
        )
        artifact_refs = self._execute(sa.select(artifacts.c.id, artifacts.c.ref).where(artifact_where))

        work = self._tables[WorkItem]
        with self._begin() as conn:
            deleted = conn.execute(
                sa.delete(table)
                .where(table.c.id == entity_id, table.c.deleted_at.is_not(None))
                .returning(table.c.id)
            ).first()
            if deleted is None:
                return  # another purge got there first (and recorded it), or it was restored while this one went on
            conn.execute(
                self._audit_log_insert(actor.id, models.AuditAction.PURGE, entity_type, {entity_id: details})
            )
            for artifact_id, ref in artifact_refs:
                conn.execute(
                    self._insert_ignoring_conflicts(work).values(
                        sql.row_values(blob_deletion(artifact_id, ref, requested_by=actor.id))
                    )
                )

    def delete_project(self, project_id: models.ProjectId, actor: models.User) -> None:
        """Soft-delete a project and cascade to its experiments, runs, and artifacts. Requires `Scope.PROJECT_DELETE`."""
        self._mark_deleted(
            models.Project,
            project_id,
            actor,
            entity_type=models.EntityType.PROJECT,
            action=models.AuditAction.SOFT_DELETE,
        )

    def restore_project(self, project_id: models.ProjectId, actor: models.User) -> None:
        """Restore a soft-deleted project and every experiment/run/artifact deleted with it. Requires `Scope.RESTORE`."""
        self._mark_deleted(
            models.Project,
            project_id,
            actor,
            entity_type=models.EntityType.PROJECT,
            action=models.AuditAction.RESTORE,
        )

    def purge_project(
        self, project_id: models.ProjectId, actor: models.User, *, pace: models.Pace | None = None
    ) -> None:
        """Permanently delete an already soft-deleted project and everything under it, in chunks (`_drain_big_tables`)."""
        self._purge(models.Project, project_id, actor, entity_type=models.EntityType.PROJECT, pace=pace)

    def delete_experiment(self, experiment_id: models.ExperimentId, actor: models.User) -> None:
        """Soft-delete an experiment and cascade to its runs and artifacts. Requires `Scope.EXPERIMENT_DELETE`."""
        self._mark_deleted(
            models.Experiment,
            experiment_id,
            actor,
            entity_type=models.EntityType.EXPERIMENT,
            action=models.AuditAction.SOFT_DELETE,
        )

    def restore_experiment(self, experiment_id: models.ExperimentId, actor: models.User) -> None:
        """Restore a soft-deleted experiment and every run/artifact deleted with it. Requires `Scope.RESTORE`."""
        self._mark_deleted(
            models.Experiment,
            experiment_id,
            actor,
            entity_type=models.EntityType.EXPERIMENT,
            action=models.AuditAction.RESTORE,
        )

    def purge_experiment(
        self, experiment_id: models.ExperimentId, actor: models.User, *, pace: models.Pace | None = None
    ) -> None:
        """Permanently delete an already soft-deleted experiment and everything under it, in chunks."""
        self._purge(
            models.Experiment, experiment_id, actor, entity_type=models.EntityType.EXPERIMENT, pace=pace
        )

    # -- Merging -----------------------------------------------------------------------------------
    #
    # A merge moves every row that references the source (`_referencing`) to the target, in one transaction, then deletes
    # the emptied source. What a unique index would let only one of the two keep (a grant to one person, a tag's name, an
    # experiment's shared layout) is settled first: the source's role is carried up, its tag folded into the target's,
    # its layout and plugin settings dropped. It rewrites every row logged to the source: one statement a table, so a very
    # large experiment holds the database for as long as that takes.

    def merge_projects(
        self, source_id: models.ProjectId, target_id: models.ProjectId, actor: models.User
    ) -> None:
        """See `DataStore.merge_projects`."""
        experiments, settings = self._tables[models.Experiment], self._tables[models.ScopedSetting]
        live = experiments.c.deleted_at.is_(None)
        with self._begin() as conn:
            self._lock_for_merge(conn, models.Project, source_id, target_id)
            # The target's experiment a name finds is its first (as `get_or_create_experiment` finds it).
            named: dict[str, models.ExperimentId] = {}
            for experiment_id, name in conn.execute(
                sa.select(experiments.c.id, experiments.c.name)
                .where(experiments.c.project_id == target_id, live)
                .order_by(experiments.c.id)
            ):
                named.setdefault(name, experiment_id)
            clashes = [
                (experiment_id, named[name])
                for experiment_id, name in conn.execute(
                    sa.select(experiments.c.id, experiments.c.name).where(
                        experiments.c.project_id == source_id, live
                    )
                )
                if name in named
            ]
            self._carry_access(conn, source_id, target_id)
            self._fold_tags(conn, source_id, target_id)
            conn.execute(
                sa.delete(settings).where(
                    settings.c.project_id == source_id, settings.c.experiment_id.is_(None)
                )
            )
            moved = self._move_references(conn, models.Project, source_id, target_id)
            for source_experiment, target_experiment in clashes:
                self._merge_experiment_on(conn, source_experiment, target_experiment, actor)
            self._delete_merged(
                conn, models.Project, source_id, actor, {"into": target_id, "merged": len(clashes), **moved}
            )
        self._touch_merged({target for _, target in clashes})

    def merge_experiments(
        self, source_id: models.ExperimentId, target_id: models.ExperimentId, actor: models.User
    ) -> None:
        """See `DataStore.merge_experiments`."""
        experiments = self._tables[models.Experiment]
        with self._begin() as conn:
            self._lock_for_merge(conn, models.Experiment, source_id, target_id)
            projects = set(
                conn.execute(
                    sa.select(experiments.c.project_id).where(experiments.c.id.in_((source_id, target_id)))
                ).scalars()
            )
            if len(projects) != 1:
                msg = f"Experiments {source_id} and {target_id} are of different projects: merge the projects"
                raise models.MergeRefusedError(msg)
            self._merge_experiment_on(conn, source_id, target_id, actor)
        self._touch_merged({target_id})

    def _lock_for_merge(
        self, conn: sa.Connection, model: type[BaseModel], source_id: int, target_id: int
    ) -> None:
        """Lock both rows of a merge (`_lock_live`), the lower id first so two merges of one pair never deadlock."""
        if source_id == target_id:
            msg = f"{model.__name__} {source_id} can't be merged into itself"
            raise models.MergeRefusedError(msg)
        for entity_id in sorted((source_id, target_id)):
            self._lock_live(conn, model, entity_id)
        self._hold_for_delete(conn, model, source_id)

    def _hold_for_delete(self, conn: sa.Connection, model: type[BaseModel], entity_id: int) -> None:
        """
        Take the lock on `entity_id` its delete needs, now: what is created under it meanwhile then waits, and finds it gone.

        On Postgres, an insert that references a row shares a lock with `_lock_live`'s write, which changes no key: one let
        through would be deleted with the row it names. SQLite's first write already locked the whole database.
        """
        table = self._tables[model]
        conn.execute(sa.select(table.c.id).where(table.c.id == entity_id).with_for_update())

    def _merge_experiment_on(
        self, conn: sa.Connection, source_id: int, target_id: int, actor: models.User
    ) -> None:
        """
        Merge experiment `source_id` into `target_id`, in `conn`'s transaction: the work of `merge_experiments`.

        The target is locked live (again, for `merge_experiments`), so runs never move into one trashed meanwhile.
        """
        self._lock_live(conn, models.Experiment, target_id)
        self._hold_for_delete(conn, models.Experiment, source_id)
        runs, pages, settings = (self._tables[m] for m in (models.Run, models.Page, models.ScopedSetting))
        if conn.execute(
            sa.select(runs.c.id)
            .where(
                runs.c.experiment_id == source_id,
                runs.c.status == models.RunStatus.RUNNING.value,
                runs.c.deleted_at.is_(None),
            )
            .limit(1)
        ).first():
            msg = f"Experiment {source_id} has a run still running: merge it once its runs have ended"
            raise models.MergeRefusedError(msg)
        if conn.execute(
            sa.select(pages.c.id).where(pages.c.experiment_id == target_id, pages.c.owner_id.is_(None))
        ).first():
            conn.execute(
                sa.delete(pages).where(pages.c.experiment_id == source_id, pages.c.owner_id.is_(None))
            )
        conn.execute(sa.delete(settings).where(settings.c.experiment_id == source_id))
        moved = self._move_references(conn, models.Experiment, source_id, target_id)
        self._delete_merged(conn, models.Experiment, source_id, actor, {"into": target_id, **moved})

    def _carry_access(self, conn: sa.Connection, source_id: int, target_id: int) -> None:
        """
        Give whoever has a role on project `source_id` at least that role on `target_id`: grants, invites, and everyone.

        A grantee of both keeps the target's grant, raised to the source's role if that is more; the rest of the source's
        grants and invites move over with everything else (`_move_references`).
        """
        projects, grants, invites = (
            self._tables[m] for m in (models.Project, models.ProjectGrant, models.ProjectInvite)
        )
        for table, grantee in ((grants, (grants.c.user_id, grants.c.group)), (invites, (invites.c.email,))):
            held = {
                tuple(key): (row_id, role)
                for row_id, *key, role in conn.execute(
                    sa.select(table.c.id, *grantee, table.c.role).where(table.c.project_id == target_id)
                )
            }
            for source_row_id, *key, role in conn.execute(
                sa.select(table.c.id, *grantee, table.c.role).where(table.c.project_id == source_id)
            ):
                if (both := held.get(tuple(key))) is None:
                    continue
                target_row_id, target_role = both
                conn.execute(
                    sa.update(table)
                    .where(table.c.id == int(target_row_id))
                    .values(role=_greater(target_role, role))
                )
                conn.execute(sa.delete(table).where(table.c.id == int(source_row_id)))
        source_role, target_role = (
            conn.execute(sa.select(projects.c.everyone_role).where(projects.c.id == project_id)).scalar_one()
            for project_id in (source_id, target_id)
        )
        conn.execute(
            sa.update(projects)
            .where(projects.c.id == target_id)
            .values(everyone_role=_greater(target_role, source_role))
        )

    def _fold_tags(self, conn: sa.Connection, source_id: int, target_id: int) -> None:
        """Retag the runs of each tag of project `source_id` the target has one of that name of with the target's."""
        tags, run_tags = self._tables[models.Tag], self._tables[models.RunTag]
        theirs = tags.alias("theirs")
        for source_tag, target_tag in conn.execute(
            sa.select(tags.c.id, theirs.c.id)
            .join(theirs, sa.and_(theirs.c.name == tags.c.name, theirs.c.project_id == target_id))
            .where(tags.c.project_id == source_id)
        ):
            conn.execute(
                sa.update(run_tags).where(run_tags.c.tag_id == int(source_tag)).values(tag_id=target_tag)
            )
            conn.execute(sa.delete(tags).where(tags.c.id == int(source_tag)))

    def _move_references(
        self, conn: sa.Connection, model: type[BaseModel], source_id: int, target_id: int
    ) -> dict[str, int]:
        """Point every row referencing `model`'s `source_id` (`_referencing`) at `target_id`: how many of each table moved."""
        moved: dict[str, int] = {}
        for child, column in _referencing(model):
            table = self._tables[child]
            count = conn.execute(
                sa.update(table).where(table.c[column] == source_id).values({column: target_id})
            ).rowcount
            if count:
                moved[table.name] = moved.get(table.name, 0) + count
        return moved

    def _delete_merged(
        self,
        conn: sa.Connection,
        model: type[BaseModel],
        source_id: int,
        actor: models.User,
        details: dict[str, int],
    ) -> None:
        """Delete the source of a merge, emptied, for good, and record the merge in the audit log."""
        table = self._tables[model]
        conn.execute(sa.delete(table).where(table.c.id == source_id))
        conn.execute(
            self._audit_log_insert(
                actor.id, models.AuditAction.MERGE, _MERGEABLE[model], {source_id: details}
            )
        )

    def _touch_merged(self, experiment_ids: set[models.ExperimentId]) -> None:
        """Tell the live pages of the experiments merged into that their runs and notes changed."""
        self._touch(experiment_ids, _Touch.ACTIVITY)
        self._touch(experiment_ids, _Touch.NOTES)

    def delete_run(self, run_id: models.RunId, actor: models.User) -> None:
        """Soft-delete a run and cascade to its artifacts. Requires `Scope.RUN_DELETE`."""
        self._mark_deleted(
            models.Run,
            run_id,
            actor,
            entity_type=models.EntityType.RUN,
            action=models.AuditAction.SOFT_DELETE,
        )

    def delete_runs(
        self, run_ids: frozenset[models.RunId], actor: models.User, *, spare_kept: bool = False
    ) -> frozenset[models.RunId]:
        """
        Soft-delete each of `run_ids` as `delete_run` does, a batch of runs to a transaction.

        Every id is checked first, so one that does not exist or is already deleted refuses the whole call before any run is
        touched. A batch is one statement for the runs, one for what they own, and one audit entry for each run (with the
        counts of what it owned, as `delete_run` records them): not a transaction for every run, which a selection of
        thousands made take seconds for each thousand. All of them are stamped with one `deleted_at`: a restore of one run
        matches that stamp among what it owns alone, so it brings back its own artifacts and no other run's. A run someone
        else deletes after the check (retention, say) is deleted all the same, and only left out of the ids returned: the
        call never fails part-way with some batches deleted.

        With `spare_kept`, a run that is kept is left alone, and the call says which it deleted: the statement itself
        carries `kept_at IS NULL` (and what a run owns follows only the runs this statement stamped), so a run kept at
        any moment before it is never deleted, however long ago the caller chose it, and has no audit entry: an entry is
        written for each run the statement stamped, and only for those.

        Requires `Scope.RUN_DELETE`.
        """
        runs = self._tables[models.Run]
        live = {
            run_id
            for batch in _in_batches(run_ids)
            for (run_id,) in self._execute(
                sa.select(runs.c.id).where(runs.c.id.in_(batch), runs.c.deleted_at.is_(None))
            )
        }
        if gone := run_ids - live:
            msg = f"Run {min(gone)} does not exist or is already deleted"
            raise ValueError(msg)
        stamp = {"deleted_at": pendulum.now(pendulum.UTC), "deleted_by": actor.id}
        owned = [self._owned_by_runs(path) for path in _cascade_targets(models.Run, within=SOFT_DELETABLE)]
        spared: list[sa.ColumnElement[bool]] = [runs.c.kept_at.is_(None)] if spare_kept else []
        deleted = set[models.RunId]()
        for batch in _in_batches(run_ids):
            # Counted before the mutation, as `_mark_deleted` does, for the audit entries.
            counts: dict[models.RunId, dict[str, int]] = {
                run_id: dict.fromkeys((t.name for t, _ in owned), 0) for run_id in batch
            }
            for table, column in owned:
                for run_id, count in self._execute(
                    sa.select(column, sa.func.count())
                    .where(column.in_(batch), table.c.deleted_at.is_(None))
                    .group_by(column)
                ):
                    counts[run_id][table.name] = count
            with self._begin() as conn:
                done = {
                    run_id
                    for (run_id,) in conn.execute(
                        sa.update(runs)
                        .where(runs.c.id.in_(batch), runs.c.deleted_at.is_(None), *spared)
                        .values(stamp)
                        .returning(runs.c.id)
                    )
                }
                if done:
                    # What a spared run owns is left too, and it has no audit entry: only the runs stamped have either.
                    for table, column in owned:
                        conn.execute(
                            sa.update(table)
                            .where(column.in_(done), table.c.deleted_at.is_(None))
                            .values(stamp)
                        )
                    conn.execute(
                        self._audit_log_insert(
                            actor.id,
                            models.AuditAction.SOFT_DELETE,
                            models.EntityType.RUN,
                            {run_id: counts[run_id] for run_id in done},
                        )
                    )
            deleted |= done
        return frozenset(deleted)

    def _owned_by_runs(self, path: CascadePath) -> tuple[sa.Table, sa.Column[Any]]:
        """A table a run owns, and its column that says whose each row is: its audit entries count them for each run."""
        ((table, column),) = path  # a deeper path would need a join to say whose each row is
        return self._tables[table], self._tables[table].c[column]

    def restore_run(self, run_id: models.RunId, actor: models.User) -> None:
        """Restore a soft-deleted run and every artifact deleted with it. Requires `Scope.RESTORE`."""
        self._mark_deleted(
            models.Run, run_id, actor, entity_type=models.EntityType.RUN, action=models.AuditAction.RESTORE
        )

    def purge_run(self, run_id: models.RunId, actor: models.User, *, pace: models.Pace | None = None) -> None:
        """Permanently delete an already soft-deleted run and everything under it, in chunks."""
        self._purge(models.Run, run_id, actor, entity_type=models.EntityType.RUN, pace=pace)

    def delete_artifact(self, artifact_id: int, actor: models.User) -> None:
        """Soft-delete a single artifact (a leaf -- nothing depends on it). Requires `Scope.ARTIFACT_DELETE`."""
        self._mark_deleted(
            models.Artifact,
            artifact_id,
            actor,
            entity_type=models.EntityType.ARTIFACT,
            action=models.AuditAction.SOFT_DELETE,
        )

    def restore_artifact(self, artifact_id: int, actor: models.User) -> None:
        """Restore a soft-deleted artifact. Requires `Scope.RESTORE`."""
        self._mark_deleted(
            models.Artifact,
            artifact_id,
            actor,
            entity_type=models.EntityType.ARTIFACT,
            action=models.AuditAction.RESTORE,
        )

    def purge_artifact(self, artifact_id: int, actor: models.User) -> None:
        """Permanently delete an already soft-deleted artifact."""
        self._purge(models.Artifact, artifact_id, actor, entity_type=models.EntityType.ARTIFACT)

    def list_audit_log(
        self,
        actor: models.User,  # noqa: ARG002 -- part of the `DataStore` contract; enforced by `AuthorizingDataStore`
        limit: int = 100,
        offset: int = 0,
    ) -> Iterator[models.AuditLogEntry]:
        """List audit log entries, most recent first, for a trash/admin view. Requires `Scope.AUDIT_LOG_READ`."""
        log = self._tables[models.AuditLogEntry]
        yield from self._fetch(
            models.AuditLogEntry,
            # Entries made in one clock tick share a timestamp: the later id is the later entry.
            sa.select(log).order_by(log.c.timestamp_utc.desc(), log.c.id.desc()).limit(limit).offset(offset),
        )

    def _list_deleted[RowT: BaseModel](self, model: type[RowT], *, limit: int, offset: int) -> Iterator[RowT]:
        """
        Shared query behind every `list_deleted_*` method: most-recently-deleted first, capped.

        A project's cascade can soft-delete everything under it in one go -- easily thousands of
        artifact rows for a training-heavy project -- so this is never unbounded: callers always
        get a page, never "every row," the same discipline `list_audit_log` already follows.
        """
        table = self._tables[model]
        yield from self._fetch(
            model,
            sa.select(table)
            .where(table.c.deleted_at.is_not(None))
            # Runs deleted together share a stamp: the later id is the later run, and a page never repeats or skips one.
            .order_by(table.c.deleted_at.desc(), table.c.id.desc())
            .limit(limit)
            .offset(offset),
        )

    def list_deleted_projects(self, limit: int = 100, offset: int = 0) -> Iterator[models.Project]:
        """List soft-deleted projects, most recently deleted first, for a trash/admin view."""
        yield from self._list_deleted(models.Project, limit=limit, offset=offset)

    def list_deleted_experiments(self, limit: int = 100, offset: int = 0) -> Iterator[models.Experiment]:
        """List soft-deleted experiments, most recently deleted first, for a trash/admin view."""
        yield from self._list_deleted(models.Experiment, limit=limit, offset=offset)

    def list_deleted_runs(self, limit: int = 100, offset: int = 0) -> Iterator[models.Run]:
        """List soft-deleted runs, most recently deleted first, for a trash/admin view."""
        yield from self._list_deleted(models.Run, limit=limit, offset=offset)

    def list_deleted_artifacts(self, limit: int = 100, offset: int = 0) -> Iterator[models.Artifact]:
        """List soft-deleted artifacts, most recently deleted first, for a trash/admin view."""
        yield from self._list_deleted(models.Artifact, limit=limit, offset=offset)

    def trashed_before(self, entity_type: models.EntityType, cutoff: datetime, *, limit: int) -> list[int]:
        """What has been in the Trash since before `cutoff`, longest first, found by its partial `deleted_at` index."""
        table = self._tables[_trashable(entity_type)]
        rows = self._execute(
            sa.select(table.c.id)
            .where(table.c.deleted_at.is_not(None), table.c.deleted_at < cutoff)
            .order_by(table.c.deleted_at, table.c.id)
            .limit(limit)
        )
        return [entity_id for (entity_id,) in rows]
