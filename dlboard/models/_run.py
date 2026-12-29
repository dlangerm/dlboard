"""A run of an experiment."""

import random

import coolname
import pendulum
from pydantic import AwareDatetime, BaseModel, Field

from dlboard._compat import StrEnum
from dlboard.models._ids import ExperimentId, RunId, UserId

# coolname draws from the global `random` module by default. A script that seeds `random` (as
# `pytorch_lightning.seed_everything` does) would then get the same run names every time, and naming a
# run would advance that script's own random sequence. Drawing from the OS keeps both off the user's RNG.
coolname.replace_random(random.SystemRandom())


class RunStatus(StrEnum):
    """
    Where a run is, as its client last reported it.

    Written to a database column and sent over the REST API as the plain string value, so a value is
    never renamed or removed -- see `docs/compatibility.md`.
    """

    RUNNING = "running"
    """Started, and not yet reported done -- including a run whose process died without a word."""
    FINISHED = "finished"
    """The client reported it ended normally."""
    FAILED = "failed"
    """The client reported it ended with an error."""
    UNKNOWN = "unknown"
    """Ended, but its client never said how: a script that exited without Lightning finalizing the logger."""


class NewRun(BaseModel, frozen=True, extra="ignore"):
    """A run within an experiment. `extra="ignore"`: this crosses the wire -- see `dlboard._wire`."""

    experiment_id: ExperimentId
    """The experiment ID to use for this run."""

    name: str | None = Field(default_factory=lambda: coolname.generate_slug(2))
    """
    A human-readable name for this run, e.g. "uptight-yak".

    Auto-generated (a two-word `coolname` slug) whenever a run is created without one -- this is a
    `default_factory`, not a plain default, so it only fires when the field is *omitted* at
    construction, never when it's explicitly passed as `None`. That distinction is what keeps a
    run row persisted before this field existed (where the database genuinely has `NULL`, not
    "omitted") from retroactively growing a name on the next read: `None` stays `None`, and the UI
    still falls back to `Run {id}` for those.
    """

    created_by: UserId | None = None
    """The user who created this run, if known."""

    created_at: AwareDatetime = Field(default_factory=lambda: pendulum.now(pendulum.UTC))
    """When this run was created."""

    status: RunStatus | None = RunStatus.RUNNING
    """
    Where this run is. A new run is `RUNNING`; `None` only for a run stored before status was
    tracked, which is shown as having no status rather than guessed at (like `name`).
    """


class Run(NewRun, frozen=True, extra="ignore"):
    """A run stored in the database. `extra="ignore"`: this crosses the wire -- see `dlboard._wire`."""

    id: RunId
    """The ID of the run."""

    ended_at: AwareDatetime | None = None
    """
    When its client last reported it was done (`DataStore.finish_run`), if it has.

    A later stage reporting done again (Lightning finalizes after `fit` and after `test`) moves it
    later. `None` while `RUNNING`, and for a run that never reported.
    """

    last_seen_at: AwareDatetime | None = None
    """
    When the server last heard from the run's client: a batch it shipped, or a heartbeat (stamped by the server's clock).

    Kept at most a little behind (a run's batches arrive every few seconds; it is written at most twice a minute), and
    `None` for a run nothing has been heard from since this was added.
    """

    lost_at: AwareDatetime | None = None
    """
    When the server gave the run up as lost: `RUNNING`, but not heard from for long (`DLBOARD_LOST_RUN_AFTER_S`).

    Such a run is marked `UNKNOWN`, ended when it was last seen -- its process was killed (`kill -9`, the OOM killer) or
    its node lost. Cleared, and the run running again, the moment it is heard from once more.
    """

    done_at: AwareDatetime | None = None
    """
    When the server recorded how the run ended, by its own clock: its client reporting a status it didn't have
    (`finish_run`), or its being given up as lost.

    Unlike `ended_at` (a client's word, or when a lost run was last seen, either of which may be long past), it moves with
    each end and only then, so it tells one end of a run from another: run-end work is queued by it (`RunEnded`). `None`
    while the run is running, and for a run that ended before it was kept.
    """

    kept_at: AwareDatetime | None = None
    """
    When this run was kept, if it is: no retention rule deletes a kept run, and only an owner of its project deletes it.

    Not a pin (`RunPin`), which anyone who can see a run adds: keeping is what an editor does, and releasing it an owner.
    """

    kept_by: UserId | None = None
    """The user who kept this run, while it is kept."""

    rewrites: int = 0
    """
    How many batches logged a metric, histogram or artifact only at earlier steps than the run had already
    logged it at (what a run resumed from a checkpoint does, until it is past where it was), and how often one
    of its artifacts was deleted or restored on its own. Server-managed.

    A series is only ever added to, so its newest write says whether anything was logged to it, but for a step
    written behind it, which this counts (`SeriesMark`). A `DataStore` not built on `SQLStoreBase` must count
    them itself.
    """

    deleted_by: UserId | None = None
    """The user who soft-deleted this run, if it's been deleted."""

    deleted_at: AwareDatetime | None = None
    """When this run was soft-deleted, if at all. See `Project.deleted_at`."""
