"""Routes for doing general api things."""

from dataclasses import dataclass
from http import HTTPStatus
from time import perf_counter
from typing import Callable, Final, Iterable

import dash
from flask import Response, request
from pydantic import TypeAdapter, ValidationError
from structlog.stdlib import get_logger
from werkzeug.datastructures import FileStorage
from werkzeug.exceptions import NotFound

from dlboard import _wire, models, serve
from dlboard._content_encoding import ContentEncoding
from dlboard._telemetry import Attributes, attribute
from dlboard._telemetry.traces import SpanKind, span
from dlboard._version import __version__
from dlboard.models import DataStore
from dlboard.plugins.backend._answers import answer, body
from dlboard.plugins.backend._reads import READ_ROUTES
from dlboard.serve.telemetry import AttributeKey, Counter, NoAttributes, Tally, Unit

_log = get_logger(__name__)


class IncompleteUploadError(ValueError):
    """An artifact upload whose body parsed to no artifact at all: a client that gave up partway, most likely."""


@dataclass(frozen=True, slots=True)
class _FinishedAttributes(Attributes):
    status: models.RunStatus = attribute(AttributeKey.RUN_STATUS)


_METRIC_VALUES = Counter[NoAttributes](
    "dlboard.ingest.metric_values", Unit.VALUES, "Metric values accepted from training runs."
)
_ARTIFACTS = Counter[NoAttributes]("dlboard.ingest.artifacts", Unit.ARTIFACTS, "Artifacts uploaded.")
_ARTIFACT_BYTES = Counter[NoAttributes](
    "dlboard.ingest.artifact.size", Unit.BYTES, "Bytes of artifact uploads."
)
_RUNS_CREATED = Counter[NoAttributes]("dlboard.runs.created", Unit.RUNS, "Runs started.")
_RUNS_FINISHED = Counter[_FinishedAttributes](
    "dlboard.runs.finished", Unit.RUNS, "Runs reported done, by how they ended."
)


def _values_in(logged: models.LoggedMetrics) -> int:
    return len(logged.metrics)


_BATCH: Final = TypeAdapter(list[object])
"""A batch of metrics, as a list: each item is validated as it is stored, so a big batch is never held twice."""
_LINKS: Final = TypeAdapter(list[models.NewArtifactLink])


# -- Route handlers -------------------------------------------------------------------------------
#
# Split out from the `@dash.hooks.route`-decorated view functions below so the actual request
# handling -- stamping `created_by`, calling the store -- is testable directly against a real
# store, without needing a live Flask request context. Each takes an already-resolved `actor`
# rather than resolving identity itself, so identity resolution (see `dlboard.serve.get_current_user`)
# stays entirely the auth provider's concern.


def handle_create_project(
    store: DataStore[...], new: models.NewProject, actor: models.User
) -> models.Project:
    """Create a project, attributed to `actor`."""
    return store.create_project(new.model_copy(update={"created_by": actor.id}))


def handle_create_experiment(
    store: DataStore[...], new: models.NewExperiment, actor: models.User
) -> models.Experiment:
    """Create an experiment, attributed to `actor`."""
    return store.create_experiment(new.model_copy(update={"created_by": actor.id}))


def handle_get_or_create_project(
    store: DataStore[...], asked: _wire.GetOrCreateProject, actor: models.User
) -> models.Project:
    """Get or create a project by name, attributed to `actor` if it's newly created."""
    return store.get_or_create_project(asked.name, asked.description, created_by=actor.id)


def handle_get_or_create_experiment(
    store: DataStore[...], asked: _wire.GetOrCreateExperiment, actor: models.User
) -> models.Experiment:
    """Get or create an experiment by name within a project, attributed to `actor` if newly created."""
    return store.get_or_create_experiment(
        asked.project_id, asked.name, created_by=actor.id, source=asked.source
    )


def handle_create_run(store: DataStore[...], new: models.NewRun, actor: models.User) -> models.Run:
    """Create a run, attributed to `actor`."""
    created = store.create_run(new.model_copy(update={"created_by": actor.id}))
    _RUNS_CREATED.add(1)
    return created


def handle_finish_run(store: DataStore[...], run_id: models.RunId, finish: _wire.FinishRun) -> models.Run:
    """Record that run `run_id`'s client is done, as and when it reports. 404 as `handle_get_run`."""
    if store.get_run(run_id) is None:
        raise NotFound
    finished = store.finish_run(run_id, finish.status, finish.ended_at)
    _RUNS_FINISHED.add(1, _FinishedAttributes(status=finish.status))
    return finished


def handle_mark_run(
    store: DataStore[...], run_id: models.RunId, mark: _wire.MarkRun, actor: models.User
) -> models.Run:
    """
    Keep, pin and/or tag run `run_id` as `actor`, and say how the run stands. 404 as `handle_get_run`.

    The keep comes first: it needs more than a pin does, so a writer who may pin but not keep marks nothing.
    """
    if store.get_run(run_id) is None:
        raise NotFound
    if mark.keep:
        store.keep_runs(frozenset({run_id}), actor)
    if mark.pin is not None:
        store.pin_runs(actor.id, frozenset({run_id}), mark.pin)
    if mark.tags:
        store.tag_runs(frozenset({run_id}), frozenset(mark.tags), actor)
    return handle_get_run(store, run_id)


def handle_get_run(store: DataStore[...], run_id: models.RunId) -> models.Run:
    """An existing run, for a client attaching to it. 404 when it's missing, deleted or not visible to the caller."""
    run = store.get_run(run_id)
    if run is None:
        raise NotFound
    return run


def handle_log_artifacts(
    store: models.ArtifactStore[...],
    artifacts: Iterable[tuple[models.NewArtifact, FileStorage]],
    actor: models.User,
) -> None:
    """Log a batch of uploaded artifacts, each attributed to `actor`."""
    store.log_artifacts((a.model_copy(update={"created_by": actor.id}), file) for a, file in artifacts)


def handle_link_artifacts(
    data_store: DataStore[...],
    artifact_store: models.ArtifactStore[...],
    links: Iterable[models.NewArtifactLink],
    actor: models.User,
) -> None:
    """
    Register a batch of already-stored artifacts, each attributed to `actor`.

    Unlike an upload (recorded asynchronously once its blob is actually written -- see
    `BlobArtifactStore.ingest_stored_artifacts`), a link moves no bytes, so it's recorded
    synchronously here: `link_artifacts` raises `UnservableArtifactRefError` for the whole batch before
    any of it reaches `data_store`, rather than a client having to wait and find out later.
    """
    pairs = [
        (
            models.NewArtifact.model_validate(link.model_dump(exclude={"ref"}) | {"created_by": actor.id}),
            link.ref,
        )
        for link in links
    ]
    data_store.log_artifact_refs(artifact_store.link_artifacts(pairs))


def handle_delete_project(store: DataStore[...], project_id: models.ProjectId, actor: models.User) -> None:
    """Soft-delete a project, attributed to `actor`. Raises `PermissionError` without `Scope.PROJECT_DELETE`."""
    store.delete_project(project_id, actor)


def handle_restore_project(store: DataStore[...], project_id: models.ProjectId, actor: models.User) -> None:
    """Restore a soft-deleted project, attributed to `actor`. Raises `PermissionError` without `Scope.RESTORE`."""
    store.restore_project(project_id, actor)


def handle_delete_experiment(
    store: DataStore[...], experiment_id: models.ExperimentId, actor: models.User
) -> None:
    """Soft-delete an experiment, attributed to `actor`. Raises `PermissionError` without `Scope.EXPERIMENT_DELETE`."""
    store.delete_experiment(experiment_id, actor)


def handle_restore_experiment(
    store: DataStore[...], experiment_id: models.ExperimentId, actor: models.User
) -> None:
    """Restore a soft-deleted experiment, attributed to `actor`. Raises `PermissionError` without `Scope.RESTORE`."""
    store.restore_experiment(experiment_id, actor)


def handle_delete_run(store: DataStore[...], run_id: models.RunId, actor: models.User) -> None:
    """Soft-delete a run, attributed to `actor`. Raises `PermissionError` without `Scope.RUN_DELETE`."""
    store.delete_run(run_id, actor)


def handle_restore_run(store: DataStore[...], run_id: models.RunId, actor: models.User) -> None:
    """Restore a soft-deleted run, attributed to `actor`. Raises `PermissionError` without `Scope.RESTORE`."""
    store.restore_run(run_id, actor)


def handle_delete_artifact(store: DataStore[...], artifact_id: int, actor: models.User) -> None:
    """Soft-delete a single artifact, attributed to `actor`. Raises `PermissionError` without `Scope.ARTIFACT_DELETE`."""
    store.delete_artifact(artifact_id, actor)


def handle_restore_artifact(store: DataStore[...], artifact_id: int, actor: models.User) -> None:
    """Restore a soft-deleted artifact, attributed to `actor`. Raises `PermissionError` without `Scope.RESTORE`."""
    store.restore_artifact(artifact_id, actor)


# -- Routes -----------------------------------------------------------------------------------
#
# Plain functions, not `@dash.hooks.route`-decorated -- that decorator registers into a
# process-wide global registry the moment this module is *imported*, regardless of whether it's
# ever plugged into an app. That would mean anything importing this module for another reason
# (e.g. the client importing `BasicDlboardAPI`) risks registering these routes globally, and a
# process building more than one `Dash` app would register them twice. `_ROUTES` + `plug()` below
# register them onto one specific `app.server` instead, exactly once, only when this plugin is
# actually used.


def whoami() -> Response:
    """Who this request was authenticated as, plus this server's version -- the client's handshake."""
    user = serve.get_current_user()
    return answer(
        _wire.Identity(
            id=user.id,
            username=user.username,
            server_version=__version__,
            run_id=serve.find_run_scope(),
            # Every app takes them: `dlboard.serve._backend._compression`.
            accepted_encodings=tuple(ContentEncoding),
        )
    )


def log_batch() -> Response:
    """Log a batch of metrics, each validated as it is stored (a list of `LoggedMetrics`)."""
    sent = _BATCH.validate_python(request.json)
    batch = Tally((models.LoggedMetrics.model_validate(metric) for metric in sent), weigh=_values_in)
    serve.get_data_store().log_metrics(batch)
    _METRIC_VALUES.add(batch.total)
    return answer()


def log_hyperparams() -> Response:
    """Log the hyperparameters for an experiment."""
    return answer(serve.get_data_store().log_hyperparams(body(models.NewHyperParams)))


def record_run_context() -> Response:
    """Record what produced a run: its commit, command, packages and machine. A run keeps the first one."""
    return answer(serve.get_data_store().record_run_context(body(models.NewRunContext)))


def create_experiment() -> Response:
    """Create a new experiment for a project."""
    return answer(
        handle_create_experiment(serve.get_data_store(), body(models.NewExperiment), serve.get_current_user())
    )


def create_run() -> Response:
    """Create a new run for an experiment."""
    return answer(handle_create_run(serve.get_data_store(), body(models.NewRun), serve.get_current_user()))


def get_run(entity_id: models.RunId) -> Response:
    """Look up an existing run by id."""
    return answer(handle_get_run(serve.get_data_store(), entity_id))


def finish_run(entity_id: models.RunId) -> Response:
    """A run's client reports it is done (finished or failed)."""
    return answer(handle_finish_run(serve.get_data_store(), entity_id, body(_wire.FinishRun)))


def mark_run(entity_id: models.RunId) -> Response:
    """A run's client pins and/or keeps it, as it is launched."""
    return answer(
        handle_mark_run(serve.get_data_store(), entity_id, body(_wire.MarkRun), serve.get_current_user())
    )


def heartbeat(entity_id: models.RunId) -> Response:
    """A run's client says it is alive, between batches. 404 for a run that is gone, as `handle_get_run`."""
    store = serve.get_data_store()
    if store.get_run(entity_id) is None:
        raise NotFound
    store.heartbeat(entity_id)
    return answer()


def run_token(entity_id: models.RunId) -> Response:
    """A run token for run `entity_id`, as the request's user: for a job to log to the run with, and nothing else."""
    store = serve.get_data_store()
    if store.get_run(entity_id) is None:
        raise NotFound
    token, raw = serve.mint_run_token(store, serve.get_current_user(), entity_id)
    expires_at = token.expires_at
    if expires_at is None:  # `serve.mint_run_token` always sets it
        raise ValueError(token)
    return answer(_wire.RunToken(token=raw, run_id=entity_id, expires_at=expires_at))


def create_project() -> Response:
    """Create a new project."""
    return answer(
        handle_create_project(serve.get_data_store(), body(models.NewProject), serve.get_current_user())
    )


def get_or_create_project() -> Response:
    """Get or create a project by name."""
    return answer(
        handle_get_or_create_project(
            serve.get_data_store(), body(_wire.GetOrCreateProject), serve.get_current_user()
        )
    )


def get_or_create_experiment() -> Response:
    """Get or create an experiment by name within a project."""
    return answer(
        handle_get_or_create_experiment(
            serve.get_data_store(), body(_wire.GetOrCreateExperiment), serve.get_current_user()
        )
    )


def log_artifact() -> Response:
    """Log an artifact with metadata and files."""
    t0 = perf_counter()
    # The first look parses the whole multipart body, so receiving it is in here: a slow link, or a slow spool to disk.
    with span("dlboard.upload.receive", SpanKind.INTERNAL):
        files = request.files
    if not files:
        # A client that gave up partway (a timeout on a slow link) leaves a body that parses to nothing: answering 200
        # would say it landed. The client already retries whatever it sent.
        msg = "The upload holds no complete artifact: it was cut short, or sent none"
        raise IncompleteUploadError(msg)
    pairs = Tally(
        (
            models.NewArtifact.model_validate_json(part.stream.read().decode()),
            files[name.removesuffix(_wire.METADATA_PART_SUFFIX)],
        )
        for name, part in files.items()
        if part.content_type == "application/json"
    )
    try:
        handle_log_artifacts(serve.get_artifact_store(), pairs, serve.get_current_user())
        _ARTIFACTS.add(pairs.total)
        _ARTIFACT_BYTES.add(request.content_length or 0)
    finally:
        _log.debug("logging artifacts took %.3f seconds", perf_counter() - t0)
    return answer()


def link_artifact() -> Response:
    """Register a batch of already-stored artifacts by ref, with no bytes uploaded."""
    links = _LINKS.validate_python(request.json)
    handle_link_artifacts(serve.get_data_store(), serve.get_artifact_store(), links, serve.get_current_user())
    return answer()


def _entity_route[I: int](
    change: Callable[[DataStore[...], I, models.User], None],
) -> Callable[[I], Response]:
    """The route that makes `change` (a delete or a restore) to the entity its path names, as the request's user."""

    def route(entity_id: I) -> Response:
        change(serve.get_data_store(), entity_id, serve.get_current_user())
        return answer()

    return route


_ROUTES: tuple[tuple[str, list[str], Callable[..., Response]], ...] = (
    (_wire.WHOAMI_PATH, ["GET"], whoami),
    (_wire.create_path(_wire.Resource.METRICS), ["POST"], log_batch),
    (_wire.create_path(_wire.Resource.HYPERPARAMS), ["POST"], log_hyperparams),
    (_wire.create_path(_wire.Resource.RUN_CONTEXTS), ["POST"], record_run_context),
    (_wire.create_path(_wire.Resource.EXPERIMENTS), ["POST"], create_experiment),
    (_wire.create_path(_wire.Resource.RUNS), ["POST"], create_run),
    (_wire.create_path(_wire.Resource.PROJECTS), ["POST"], create_project),
    (_wire.get_or_create_path(_wire.Resource.PROJECTS), ["POST"], get_or_create_project),
    (_wire.get_or_create_path(_wire.Resource.EXPERIMENTS), ["POST"], get_or_create_experiment),
    (_wire.create_path(_wire.Resource.ARTIFACTS), ["POST"], log_artifact),
    (_wire.create_path(_wire.Resource.ARTIFACT_LINKS), ["POST"], link_artifact),
    (_wire.entity_path(_wire.Resource.PROJECTS), ["DELETE"], _entity_route(handle_delete_project)),
    (
        f"{_wire.entity_path(_wire.Resource.PROJECTS)}/restore",
        ["POST"],
        _entity_route(handle_restore_project),
    ),
    (_wire.entity_path(_wire.Resource.EXPERIMENTS), ["DELETE"], _entity_route(handle_delete_experiment)),
    (
        f"{_wire.entity_path(_wire.Resource.EXPERIMENTS)}/restore",
        ["POST"],
        _entity_route(handle_restore_experiment),
    ),
    (_wire.entity_path(_wire.Resource.RUNS), ["GET"], get_run),
    (_wire.entity_path(_wire.Resource.RUNS), ["DELETE"], _entity_route(handle_delete_run)),
    (_wire.run_path(_wire.RunCall.FINISH), ["POST"], finish_run),
    (_wire.run_path(_wire.RunCall.MARK), ["POST"], mark_run),
    (_wire.run_path(_wire.RunCall.HEARTBEAT), ["POST"], heartbeat),
    (_wire.run_path(_wire.RunCall.TOKEN), ["POST"], run_token),
    (f"{_wire.entity_path(_wire.Resource.RUNS)}/restore", ["POST"], _entity_route(handle_restore_run)),
    (_wire.entity_path(_wire.Resource.ARTIFACTS), ["DELETE"], _entity_route(handle_delete_artifact)),
    (
        f"{_wire.entity_path(_wire.Resource.ARTIFACTS)}/restore",
        ["POST"],
        _entity_route(handle_restore_artifact),
    ),
    *READ_ROUTES,
)

_RUN_CALLS: Final = frozenset(
    {whoami, log_batch, log_hyperparams, record_run_context, log_artifact, link_artifact}
    | {get_run, finish_run, mark_run, heartbeat}
)
"""
The routes a run's client calls once its run exists: the only ones a run token reaches (`serve.allow_run_tokens`).

Not a run's creation, nor a project's or an experiment's: a run token comes with its run. What each does is held to that
run by `AuthorizingDataStore`, as most of them name it in their body rather than their path.
"""

_ERROR_STATUSES: Final[tuple[tuple[type[Exception], HTTPStatus], ...]] = (
    (PermissionError, HTTPStatus.FORBIDDEN),
    (ValidationError, HTTPStatus.BAD_REQUEST),
    # A link to a ref this server's `ArtifactStore` won't serve.
    (models.UnservableArtifactRefError, HTTPStatus.BAD_REQUEST),
    # An upload cut short (the client gave up partway): answered so it is never taken for one that landed.
    (IncompleteUploadError, HTTPStatus.BAD_REQUEST),
    # A run (or what holds it) deleted, or never there: what was logged to it can never land.
    (models.EntityGoneError, HTTPStatus.NOT_FOUND),
    # A project name the caller can write to more than one of: they must pick one by id.
    (models.AmbiguousProjectError, HTTPStatus.CONFLICT),
    # A plugin refuses new runs in the project for now, and says why.
    (models.ProjectLockedError, HTTPStatus.LOCKED),
    # An artifact store that can't take an upload right now.
    (models.ArtifactStoreUnavailableError, HTTPStatus.SERVICE_UNAVAILABLE),
)
"""
The status each of the errors a request can be refused with is answered with, instead of Flask's default 500.

The client's shipping processes go by the difference (`dlboard.client._rest_api.classify_failure`): a 4xx is never sent again,
a 5xx is retried. So an error that a retry can't get past must be a 4xx here, or a client retries it forever.
"""


def _error_response(err: Exception) -> tuple[dict[str, str], HTTPStatus, dict[str, str]]:
    """`err` answered with its status in `_ERROR_STATUSES`, and its message for the client to show."""
    status = next(status for kind, status in _ERROR_STATUSES if isinstance(err, kind))
    headers: dict[str, str] = {"Retry-After": "5"} if status is HTTPStatus.SERVICE_UNAVAILABLE else {}
    return {"error": str(err)}, status, headers


def plug(app: dash.Dash) -> None:
    """Register this module's REST routes and its error -> HTTP status mappings onto `app`."""
    for path, methods, view_func in _ROUTES:
        # `_ROUTES` paths are prefix-relative (no leading slash, see `_wire.create_path`/`_wire.entity_path`)
        # -- mirrors how Dash's own `@dash.hooks.route`-registered routes get mounted, so this
        # still works under a non-default `routes_pathname_prefix`.
        prefix = str(app.config.routes_pathname_prefix)  # pyrefly: ignore [unknown-argument-type]
        full_path = prefix + path
        # One path can carry several methods (`GET`/`DELETE` on a run), so the endpoint name has to
        # be per method, not per path, or Flask rejects the second as a duplicate endpoint.
        endpoint = f"{' '.join(methods)} {full_path}"
        app.server.add_url_rule(full_path, endpoint=endpoint, view_func=view_func, methods=methods)
        if view_func in _RUN_CALLS:
            serve.allow_run_tokens(app, endpoint)
    for kind, _status in _ERROR_STATUSES:
        app.server.errorhandler(kind)(_error_response)
