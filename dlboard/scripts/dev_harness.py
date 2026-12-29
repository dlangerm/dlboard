"""
A local dev harness: start/seed/stop an isolated dlboard server for manual UI/API verification.

Every server this launches gets its own scratch directory with its own sqlite db and artifact
store, so it never touches a real deployment's data. Run via
`uv run python dlboard/scripts/dev_harness.py <command> --help`, never raw `python`.

Typical flow:
    uv run python dlboard/scripts/dev_harness.py start
    uv run python dlboard/scripts/dev_harness.py seed --dir /tmp/dlboard-harness-xyz
    # ... poke at it with curl / a browser / chromium-cli, pointed at the printed URL ...
    uv run python dlboard/scripts/dev_harness.py stop --dir /tmp/dlboard-harness-xyz
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Annotated

import cyclopts
import pendulum
import requests

from dlboard import models
from dlboard.client._rest_api import BasicDlboardAPI

app = cyclopts.App(name="dev-harness", help="Start/seed/stop an isolated dlboard dev server.")

_STATE_FILENAME = "harness.json"
_DEFAULT_HOST = "127.0.0.1"
_RUNS_WITH_HPARAMS = 2


@dataclass(frozen=True)
class HarnessState:
    """Everything `seed`/`stop` need to find a server `start` already launched."""

    pid: int
    host: str
    port: int
    directory: str

    @property
    def base_url(self) -> str:
        """The server's root URL."""
        return f"http://{self.host}:{self.port}"


def _state_path(directory: Path) -> Path:
    return directory / _STATE_FILENAME


def _load_state(directory: Path) -> HarnessState:
    return HarnessState(**json.loads(_state_path(directory).read_text()))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((_DEFAULT_HOST, 0))
        return sock.getsockname()[1]


def _wait_until_serving(base_url: str, *, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with contextlib.suppress(requests.RequestException):
            if requests.get(base_url, timeout=1).status_code < HTTPStatus.INTERNAL_SERVER_ERROR:
                return
        time.sleep(0.3)
    msg = f"Server at {base_url} did not come up within {timeout}s"
    raise TimeoutError(msg)


@app.command
def start(
    *,
    directory: Annotated[
        Path | None,
        cyclopts.Parameter(
            name="--dir",
            help="Scratch directory for this server's db/artifacts/state. Default: a fresh tempdir.",
        ),
    ] = None,
    port: Annotated[int, cyclopts.Parameter(help="Port to bind. 0 (default) picks a free one.")] = 0,
    host: Annotated[str, cyclopts.Parameter(help="Interface to bind to.")] = _DEFAULT_HOST,
) -> None:
    """Launch an isolated dlboard dev server in the background and wait until it's serving."""
    directory = directory or Path(tempfile.mkdtemp(prefix="dlboard-harness-"))
    directory.mkdir(parents=True, exist_ok=True)
    if _state_path(directory).exists():
        existing = _load_state(directory)
        print(  # dlboard-ignore[forbid-string-ignore]
            f"Already running at {existing.base_url} (pid {existing.pid}) -- stop it first."
        )
        raise SystemExit(1)

    resolved_port = port or _free_port()
    log_file = (directory / "server.log").open("w")
    process = subprocess.Popen(
        [
            "dlboard",
            "serve",
            "local",
            "--debug",
            "--sqlite-location",
            str(directory / "dev.sqlite"),
            "--artifact-store-location",
            str(directory / "artifacts"),
            "--host",
            host,
            "--port",
            str(resolved_port),
        ],
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    state = HarnessState(pid=process.pid, host=host, port=resolved_port, directory=str(directory))
    _wait_until_serving(state.base_url)
    _state_path(directory).write_text(json.dumps(asdict(state), indent=2))
    print(f"Serving at {state.base_url}")  # dlboard-ignore[forbid-string-ignore]
    print(f"Scratch dir: {directory}")  # dlboard-ignore[forbid-string-ignore]
    print(  # dlboard-ignore[forbid-string-ignore]
        f"Seed with:   uv run python dlboard/scripts/dev_harness.py seed --dir {directory}"
    )
    print(  # dlboard-ignore[forbid-string-ignore]
        f"Stop with:   uv run python dlboard/scripts/dev_harness.py stop --dir {directory}"
    )


@app.command
def stop(*, directory: Annotated[Path, cyclopts.Parameter(name="--dir")]) -> None:
    """Kill a server `start` launched (and the debug reloader's child) and remove its scratch dir."""
    state = _load_state(directory)
    # `start` launches with `start_new_session=True`, making `state.pid` its own process-group
    # leader -- signal the whole group so the `--debug` reloader's respawned child (a separate pid
    # `start` never captured) dies too, not just the launcher.
    with contextlib.suppress(ProcessLookupError):
        os.killpg(state.pid, signal.SIGTERM)
    shutil.rmtree(directory, ignore_errors=True)
    print(f"Stopped process group {state.pid}, removed {directory}")  # dlboard-ignore[forbid-string-ignore]


@dataclass(frozen=True)
class SeedResult:
    """IDs `seed` created/reused, so a caller can build URLs or chain further API calls."""

    project_id: models.ProjectId
    experiment_id: models.ExperimentId
    run_ids: list[models.RunId]
    metric_rows: int
    ingest_seconds: float
    rows_per_second: int
    upload_bytes: int
    database_bytes: int | None


def _metric_batch(
    *, experiment_id: models.ExperimentId, run_id: models.RunId, keys: list[str], steps: range
) -> list[models.LoggedMetrics]:
    """`steps` of one run, every key of `keys` logged at each one, as one upload."""
    return [
        models.LoggedMetrics(
            metrics={key: (j + 1) / (step + 1) for j, key in enumerate(keys)},
            step=step,
            experiment_id=experiment_id,
            run_id=run_id,
            timestamp_utc=pendulum.now(pendulum.UTC),
        )
        for step in steps
    ]


@app.command
def seed(  # noqa: PLR0913
    *,
    directory: Annotated[
        Path | None, cyclopts.Parameter(name="--dir", help="A directory `start` printed.")
    ] = None,
    base_url: Annotated[str | None, cyclopts.Parameter(help="Server URL, if not using --dir.")] = None,
    project: Annotated[str, cyclopts.Parameter(help="Project name (get-or-create).")] = "harness",
    experiment: Annotated[str, cyclopts.Parameter(help="Experiment name (get-or-create).")] = "exp1",
    runs: Annotated[int, cyclopts.Parameter(help="Number of runs to create.")] = 3,
    with_hparams: Annotated[
        bool, cyclopts.Parameter(help="Log a couple of hyperparameters on the first two runs.")
    ] = True,
    with_metrics: Annotated[bool, cyclopts.Parameter(help="Log metric steps on every run.")] = True,
    metric_steps: Annotated[
        int,
        cyclopts.Parameter(
            help="Steps to log per run, e.g. a large value to reproduce volume-sensitive perf issues."
        ),
    ] = 5,
    metric_keys: Annotated[
        int,
        cyclopts.Parameter(help="Distinct metric keys logged at every step, each named by --key-template."),
    ] = 1,
    key_template: Annotated[
        str, cyclopts.Parameter(help="Name of each metric key, formatted with its index as `i`.")
    ] = "metric_{i:05d}",
    steps_per_batch: Annotated[
        int,
        cyclopts.Parameter(
            help="Steps per upload request, sent straight to the REST API: a training process sends a step of many keys as items of at most 1,000 (see `DLBoardLogger.log_metrics`), so size this to the request you want to time."
        ),
    ] = 100,
) -> None:
    """Seed a running dlboard server with a project/experiment/runs via the real client API."""
    if directory is not None:
        resolved_base_url = _load_state(directory).base_url
    elif base_url is not None:
        resolved_base_url = base_url
    else:
        msg = "Pass --dir (from `start`) or --base-url."
        raise SystemExit(msg)

    api = BasicDlboardAPI(base_url=resolved_base_url)
    proj = api.get_or_create_project(project)
    exp = api.get_or_create_experiment(proj.id, name=experiment)
    keys = [key_template.format(i=i) for i in range(metric_keys)]

    run_ids: list[models.RunId] = []
    metric_rows = 0
    ingest_seconds = 0.0
    upload_bytes = 0
    for i in range(runs):
        run = api.create_run(models.NewRun(experiment_id=exp.id, name=f"run-{i + 1}"))
        run_ids.append(run.id)
        if with_hparams and i < _RUNS_WITH_HPARAMS:
            api.log_hyperparams(
                models.NewHyperParams.from_raw(
                    run.id, exp.id, {"lr": 0.01 * (i + 1), "batch_size": 32 * (i + 1)}
                )
            )
        if with_metrics:
            for first_step in range(0, metric_steps, steps_per_batch):
                batch = _metric_batch(
                    experiment_id=exp.id,
                    run_id=run.id,
                    keys=keys,
                    steps=range(first_step, min(first_step + steps_per_batch, metric_steps)),
                )
                if not upload_bytes:
                    upload_bytes = len(json.dumps([m.model_dump(mode="json") for m in batch]))
                started = time.perf_counter()
                api.log_metric_batch(batch)
                ingest_seconds += time.perf_counter() - started
            metric_rows += metric_steps * metric_keys

    rows_per_second = round(metric_rows / ingest_seconds) if ingest_seconds else 0
    database_bytes = (
        sum(path.stat().st_size for path in directory.glob("dev.sqlite*")) if directory is not None else None
    )
    result = SeedResult(
        project_id=proj.id,
        experiment_id=exp.id,
        run_ids=run_ids,
        metric_rows=metric_rows,
        ingest_seconds=round(ingest_seconds, 3),
        rows_per_second=rows_per_second,
        upload_bytes=upload_bytes,
        database_bytes=database_bytes,
    )
    print(json.dumps(asdict(result), indent=2))  # dlboard-ignore[forbid-string-ignore]
    print(f"{resolved_base_url}/experiment/{exp.id}")  # dlboard-ignore[forbid-string-ignore]


def main() -> None:
    """Entrypoint -- run via `uv run python dlboard/scripts/dev_harness.py`."""
    app()


if __name__ == "__main__":
    main()
