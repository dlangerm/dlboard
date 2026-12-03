"""
The `dlboard` console command.

Not part of the public plugin-facing API (nothing imports this to build a plugin) -- it's an
entrypoint, installed as a console script by `[project.scripts]` in `pyproject.toml`.
"""

from __future__ import annotations

import functools
import getpass
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Final

import cyclopts
import requests
import structlog
from werkzeug.serving import is_running_from_reloader

from dlboard._mp_context import SPAWN_CONTEXT
from dlboard._version import __version__
from dlboard.client._offline import sync
from dlboard.client._rest_api import DEFAULT_SERVER_URL, BasicDlboardAPI
from dlboard.client.run import DEFAULT_EXPERIMENT_NAME
from dlboard.client.run import run_token as mint_run_token
from dlboard.client.tensorboard import STATE_FILE, import_logdir
from dlboard.plugins.auth.password import create_or_reset_user, new_password_problem
from dlboard.plugins.data_stores.filesystem import AppSettings as FilesystemAppSettings
from dlboard.plugins.data_stores.sqlite import AppSettings as SqliteAppSettings
from dlboard.scripts.healthcheck import DEFAULT_PORT
from dlboard.serve import app as build_app
from dlboard.serve import get_system_data_store, resolve_plugins, run_production_server, set_setting_env
from dlboard.serve._custodian._process import CustodianProcess, die_with_parent
from dlboard.serve._logging import configure_logging as _configure_logging
from dlboard.serve._production_server import TLSSettings, WSGISettings
from dlboard.serve.telemetry import shared_prometheus_dir

if TYPE_CHECKING:
    from collections.abc import Callable

app = cyclopts.App(
    name="dlboard",
    help="dlboard: a free, self-hosted experiment-tracking server.",
    version=__version__,
)
serve_app = cyclopts.App(name="serve", help="Run the dlboard server against a specific deployment target.")
app.command(serve_app)
users_app = cyclopts.App(
    name="users", help="Manage the users of a deployment that signs people in with a password."
)
app.command(users_app)
import_app = cyclopts.App(name="import", help="Bring runs another tool logged into a dlboard server.")
app.command(import_app)

_log = structlog.stdlib.get_logger(__name__)


_DEFAULT_SQLITE_LOCATION = Path.cwd() / ".dlboard/db.sqlite"
_DEFAULT_ARTIFACT_STORE_LOCATION = Path.cwd() / ".dlboard/artifacts"

# `dlboard serve local` is just `custom` pointed at dlboard's own built-in plugin list -- resolved
# through the exact same import mechanism as a caller-supplied `--plugins module:attr` target.
_LOCAL_PLUGINS_TARGET = "dlboard.plugins:LOCAL_DEPLOYMENT_DEFAULT"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_loopback(host: str) -> bool:
    """Whether `host` only ever accepts connections from this same machine."""
    return host in _LOOPBACK_HOSTS


@dataclass(frozen=True)
class ServerRuntimeOptions:
    """Runtime options shared by every `dlboard serve` command, regardless of its plugin list."""

    debug: Annotated[
        bool, cyclopts.Parameter(help="Run the underlying Dash dev server instead of the production server.")
    ] = False
    host: Annotated[str, cyclopts.Parameter(help="Interface to bind to.")] = "127.0.0.1"
    port: Annotated[
        int,
        cyclopts.Parameter(
            env_var="DLBOARD_PORT",
            help="Port to listen on. In a container, set DLBOARD_PORT instead: the image's health check asks that one.",
        ),
    ] = DEFAULT_PORT
    workers: Annotated[
        int,
        cyclopts.Parameter(
            help="Worker processes to run (ignored in --debug, which is always single-process)."
        ),
    ] = 2
    blocking_threads: Annotated[
        int,
        cyclopts.Parameter(
            help="Blocking threads per worker for handling requests (ignored in --debug). dlboard is a "
            "sync WSGI app with modest concurrency needs, not a high-throughput API -- left unset, "
            "Granian auto-sizes this off the host's CPU count, which is oversized here and triggers "
            "its own startup warning."
        ),
    ] = 16
    url_prefix: Annotated[
        str,
        cyclopts.Parameter(
            env_var="DLBOARD_URL_PREFIX",
            help="Serve under this path prefix (e.g. 'dlboard' for https://host/dlboard/...), for a "
            "reverse proxy that forwards the full path through unchanged rather than stripping the "
            "prefix first. Leave unset to serve at the root.",
        ),
    ] = ""


def _serve(plugins_target: str, runtime: ServerRuntimeOptions) -> None:
    """
    Serve the plugin list at `plugins_target` ("module.path:attribute"), shared by every `serve` command.

    `--debug` runs Dash's own dev server (auto-reload, in-browser tracebacks) in-process, single-
    worker -- it says itself it's not for production use. Otherwise, Granian: a Rust-based,
    production-ready WSGI server with real multi-worker process isolation (a crashed worker
    doesn't take down others, and can be auto-respawned) and reverse-proxy/k8s-friendly defaults.
    """
    if runtime.debug and not _is_loopback(runtime.host):
        msg = (
            f"--debug runs Werkzeug's interactive debugger, which lets anyone who can reach it "
            f"execute arbitrary Python -- refusing to bind it to {runtime.host!r}. Drop --debug, "
            "or keep --host at its loopback default."
        )
        raise SystemExit(msg)
    if runtime.debug and TLSSettings().enabled:
        msg = "--debug serves plain HTTP only: unset DLBOARD_SSL_CERTIFICATE and DLBOARD_SSL_KEYFILE, or drop --debug."
        raise SystemExit(msg)
    if runtime.debug:
        # Flask's `run()` auto-loads a `.env`/`.flaskenv` from cwd via `python-dotenv` by default
        # (on the reloader's respawned child, specifically) -- independent of dlboard's own env-var
        # settings. Every `AppSettings` here is already resolved from `--flag`s via
        # `set_setting_env` above; a `.env` file a user keeps for unrelated local overrides
        # (`sqlite_location`, say) would otherwise silently outrank an explicit `--sqlite-location`
        # once pydantic-settings' case-insensitive env matching saw both. `setdefault` so a caller
        # who explicitly wants Flask's dotenv loading can still opt back in.
        os.environ.setdefault("FLASK_SKIP_DOTENV", "1")  # dlboard-ignore[forbid-string-ignore]
        plugins = resolve_plugins(plugins_target)
        # The custodian reads the plugin list from the environment, as Granian's workers do.
        set_setting_env(WSGISettings, "dlboard_plugins", plugins_target)
        set_setting_env(WSGISettings, "dlboard_url_prefix", runtime.url_prefix)
        # Started by the reloader's own process only: the server it restarts on every code change is a child of it, and
        # must not start a custodian of its own each time.
        custodian = None if is_running_from_reloader() else CustodianProcess()
        with shared_prometheus_dir():
            if custodian is not None:
                custodian.start()
            try:
                build_app(plugins, url_prefix=runtime.url_prefix).run(
                    host=runtime.host, port=runtime.port, debug=True
                )
            finally:
                if custodian is not None:
                    custodian.stop()
        return
    run_production_server(
        plugins_target,
        host=runtime.host,
        port=runtime.port,
        workers=runtime.workers,
        blocking_threads=runtime.blocking_threads,
        url_prefix=runtime.url_prefix,
    )


@dataclass(frozen=True)
class LocalServeOptions:
    """Options for `dlboard serve local`, grouped into one type so the command signature stays flat."""

    sqlite_location: Annotated[
        Path,
        cyclopts.Parameter(
            env_var="DLBOARD_SQLITE_LOCATION", help="Where to store the sqlite metadata database."
        ),
    ] = _DEFAULT_SQLITE_LOCATION
    artifact_store_location: Annotated[
        Path,
        cyclopts.Parameter(
            env_var="DLBOARD_ARTIFACT_STORE_LOCATION", help="Where to store artifact blobs on disk."
        ),
    ] = _DEFAULT_ARTIFACT_STORE_LOCATION
    i_understand_anyone_who_can_reach_this_is_an_admin: Annotated[
        bool,
        cyclopts.Parameter(
            help="Required to bind --host to anything but loopback. `serve local` has no sign-in -- "
            "every request is treated as the same admin user, including purge. Put a real auth "
            "provider in front (`serve custom` with `PASSWORD_AUTH`) before exposing this past your "
            "own machine, unless you're fronting it with your own access control."
        ),
    ] = False
    logdir: Annotated[
        Path | None,
        cyclopts.Parameter(
            help="A folder runs logged offline to (`DLBOARD_OFFLINE_DIR`, or a `file://` server URL): brought in as "
            "the server starts, and followed for as long as it runs."
        ),
    ] = None
    tensorboard_logdir: Annotated[
        Path | None,
        cyclopts.Parameter(
            help="A TensorBoard logdir, imported and followed the same way (`dlboard import tensorboard`)."
        ),
    ] = None
    tensorboard_project: Annotated[
        str, cyclopts.Parameter(help="The project --tensorboard-logdir is imported into.")
    ] = "tensorboard"
    runtime: Annotated[ServerRuntimeOptions, cyclopts.Parameter(name="*")] = field(
        default_factory=ServerRuntimeOptions
    )


_DEFAULT_LOCAL_SERVE_OPTIONS = LocalServeOptions()
_FOLLOW_INTERVAL_S: Final = 10.0
"""How often `serve local` looks for what is new in a folder it follows."""


def _bring_in(bring: Callable[[], object], every: float | None, say: Callable[[str], object]) -> None:
    """
    `bring()` once, or every `every` seconds for as long as this runs, saying (`say`) what each pass brought in.

    Run once, a failure is the command's own. Repeated, a pass that fails is logged and the next is tried as usual, going
    on from where the last stopped (`dlboard.client._resumable`); a server not answering (not up yet, or restarting) is
    waited out quietly.
    """
    while True:
        try:
            say(f"Brought in {bring()}")
        except requests.ConnectionError:
            if every is None:
                raise
            _log.debug("The server is not answering")
        except Exception:
            if every is None:
                raise
            _log.warning(
                "Bringing in what is new failed; the next pass goes on from where it stopped", exc_info=True
            )
        if every is None:
            return
        time.sleep(every)


def _follow(bring: Callable[[BasicDlboardAPI], object], server: str, parent_pid: int) -> None:
    """
    Bring what is new into the server at `server` (`bring(api)`) every `_FOLLOW_INTERVAL_S`, for as long as it runs.

    Its own process, which dies with the server's, `parent_pid` (`die_with_parent`).
    """
    die_with_parent(parent_pid)
    _configure_logging()
    api = BasicDlboardAPI(server)
    _bring_in(functools.partial(bring, api), _FOLLOW_INTERVAL_S, _log.info)


def _start_following(opts: LocalServeOptions) -> None:
    """Follow the folders `serve local` was told to bring in, each in a process of its own, against the server it starts."""
    host = "127.0.0.1" if opts.runtime.host in {"0.0.0.0", "::"} else opts.runtime.host
    server = f"http://{host}:{opts.runtime.port}/{opts.runtime.url_prefix}".rstrip("/")
    brought: list[Callable[[BasicDlboardAPI], object]] = [
        *([functools.partial(sync, folder=opts.logdir)] if opts.logdir is not None else []),
        *(
            [
                functools.partial(
                    import_logdir, logdir=opts.tensorboard_logdir, project=opts.tensorboard_project
                )
            ]
            if opts.tensorboard_logdir is not None
            else []
        ),
    ]
    for bring in brought:
        SPAWN_CONTEXT.Process(
            target=_follow, args=(bring, server, os.getpid()), name="dlboard-follow", daemon=True
        ).start()


@serve_app.command
def local(
    *, opts: Annotated[LocalServeOptions, cyclopts.Parameter(name="*")] = _DEFAULT_LOCAL_SERVE_OPTIONS
) -> None:
    """Run the dlboard server locally -- anonymous, single-user, just like `tensorboard`."""
    _configure_logging()
    if not _is_loopback(opts.runtime.host) and not opts.i_understand_anyone_who_can_reach_this_is_an_admin:
        msg = (
            f"`serve local` has no sign-in -- anyone who can reach {opts.runtime.host!r} is a full "
            "admin, including purge. Pass --i-understand-anyone-who-can-reach-this-is-an-admin to "
            "proceed anyway (e.g. behind your own network boundary or reverse-proxy auth), or use "
            "`serve custom` with a real auth provider (see dlboard.plugins.PASSWORD_AUTH) instead."
        )
        raise SystemExit(msg)
    if (opts.logdir or opts.tensorboard_logdir) and TLSSettings().enabled:
        # They ship to this server over loopback, where its certificate (made out to its name) can't be verified.
        msg = (
            "--logdir and --tensorboard-logdir don't work with native TLS. Run `dlboard sync --watch` or "
            "`dlboard import tensorboard --watch` against the server's https:// URL instead."
        )
        raise SystemExit(msg)
    set_setting_env(SqliteAppSettings, "sqlite_location", opts.sqlite_location)
    set_setting_env(FilesystemAppSettings, "artifact_store_location", opts.artifact_store_location)
    _log.info("dlboard server is starting...")
    _start_following(opts)
    _serve(_LOCAL_PLUGINS_TARGET, opts.runtime)


@dataclass(frozen=True)
class CustomServeOptions:
    """Options for `dlboard serve custom`, grouped into one type so the command signature stays flat."""

    plugins: Annotated[
        str,
        cyclopts.Parameter(
            env_var="DLBOARD_PLUGINS",
            help='Import path to a `list[PluginProtocol]`, e.g. "myapp.deployment:PLUGINS". Storage, '
            "auth, pages, charts, and themes all come from this list -- dlboard's own "
            "`dlboard.plugins.LOCAL_DEPLOYMENT` is a `list[PluginProtocol]` of the same shape.",
        ),
    ]
    runtime: Annotated[ServerRuntimeOptions, cyclopts.Parameter(name="*")] = field(
        default_factory=ServerRuntimeOptions
    )


@serve_app.command
def custom(*, opts: Annotated[CustomServeOptions, cyclopts.Parameter(name="*")]) -> None:
    """Run the dlboard server against a caller-supplied plugin list -- storage, auth, and all."""
    _configure_logging()
    _log.info("dlboard server is starting...")
    _serve(opts.plugins, opts.runtime)


@users_app.command
def set_password(
    username: str,
    *,
    plugins: Annotated[
        str,
        cyclopts.Parameter(
            env_var="DLBOARD_PLUGINS",
            help="The deployment's plugin list (the same `--plugins` it's served with), so this writes to its database.",
        ),
    ],
    admin: Annotated[bool, cyclopts.Parameter(help="Also make them an admin.")] = False,
) -> None:
    """Create a password user, or reset an existing one's password -- e.g. to make a deployment's first admin."""
    _configure_logging()
    password = getpass.getpass(f"New password for {username}: ")
    problem = new_password_problem(password, getpass.getpass("Confirm it: "))
    if problem is not None:
        raise SystemExit(problem)
    store = get_system_data_store(build_app(resolve_plugins(plugins)))
    user = create_or_reset_user(store, username, password, admin=admin)
    _log.warning(f"Saved {user.username}" + (" (admin)" if admin else ""))


@dataclass(frozen=True)
class TensorboardImportOptions:
    """Options for `dlboard import tensorboard`, grouped into one type so the command signature stays flat."""

    project: Annotated[str, cyclopts.Parameter(help="The project to import into, made if it is not there.")]
    experiment: Annotated[
        str | None, cyclopts.Parameter(help="The experiment the logdir becomes: by default, named after it.")
    ] = None
    server: Annotated[
        str,
        cyclopts.Parameter(help="The dlboard server to import into (with an API token in DLBOARD_API_KEY)."),
    ] = DEFAULT_SERVER_URL
    state: Annotated[
        Path | None,
        cyclopts.Parameter(
            help=f"Where to keep how far each event file was read: by default {STATE_FILE} in the logdir."
        ),
    ] = None
    watch: Annotated[
        float | None,
        cyclopts.Parameter(
            help="Keep importing what is new every this many seconds, for runs still writing, until stopped."
        ),
    ] = None


@import_app.command
def tensorboard(
    logdir: Path, *, opts: Annotated[TensorboardImportOptions, cyclopts.Parameter(name="*")]
) -> None:
    """Import a TensorBoard logdir: the logdir is an experiment, and each directory of event files in it a run."""
    _configure_logging()
    bring = functools.partial(
        import_logdir,
        BasicDlboardAPI(opts.server),
        logdir,
        project=opts.project,
        experiment=opts.experiment,
        state_path=opts.state,
    )
    _bring_in(bring, opts.watch, _log.warning)


@app.command(name="sync")
def sync_folder(
    folder: Path,
    *,
    server: Annotated[
        str, cyclopts.Parameter(help="The dlboard server to sync to (with an API token in DLBOARD_API_KEY).")
    ] = DEFAULT_SERVER_URL,
    watch: Annotated[
        float | None,
        cyclopts.Parameter(
            help="Keep syncing what is new every this many seconds, for runs still logging, until stopped."
        ),
    ] = None,
) -> None:
    """Send the runs logged offline to `folder` to a server: only what is new since the last sync of it there."""
    _configure_logging()
    _bring_in(functools.partial(sync, BasicDlboardAPI(server), folder), watch, _log.warning)


@app.command(name="run-token")
def run_token(
    *,
    project: Annotated[str | None, cyclopts.Parameter(help="The project to start a new run in.")] = None,
    experiment: Annotated[str, cyclopts.Parameter(help="Its experiment.")] = DEFAULT_EXPERIMENT_NAME,
    name: Annotated[
        str | None, cyclopts.Parameter(help="The new run's name (one is made up otherwise).")
    ] = None,
    run_id: Annotated[
        int | None, cyclopts.Parameter(help="An existing run to mint a token for, instead of starting one.")
    ] = None,
    server: Annotated[
        str, cyclopts.Parameter(help="The dlboard server (with your API token in DLBOARD_API_KEY).")
    ] = DEFAULT_SERVER_URL,
) -> None:
    """
    Start a run (or take `--run-id`'s) and print a token that logs to it alone, for a job to carry as DLBOARD_API_KEY.

    The job's `init`/`DLBoardLogger` then logs to that run, and nothing else can be done with the token: it never needs
    your own. For example: `DLBOARD_API_KEY=$(dlboard run-token --project vision) sbatch train.sh`.
    """
    try:
        minted = mint_run_token(project, experiment, name=name, run_id=run_id, server_url=server)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    # The token alone on stdout, for a shell to pass on; what it is for, beside it on stderr. No logging set up: it would
    # write to stdout too.
    sys.stderr.write(
        f"A token for run {minted.run_id}, which logs to it alone; unused, it stops at {minted.expires_at.isoformat()}\n"
    )
    sys.stdout.write(f"{minted.token}\n")


def main() -> None:
    """Entrypoint for the installed `dlboard` console script."""
    app()


if __name__ == "__main__":
    main()
