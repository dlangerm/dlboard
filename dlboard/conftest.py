"""Shared fixtures and Dash-component helpers for the test suite."""

from __future__ import annotations

import inspect
import json
import shutil
import socket
import subprocess
import threading
import time
import typing
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum, IntEnum, StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, cast
from urllib.parse import parse_qsl, urlsplit

import dash
import pandas as pd
import pendulum
import pytest
import sqlalchemy as sa
from dash import _dash_renderer
from flask import Flask
from hypothesis import settings
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client.parser import text_string_to_metric_families
from pydantic import AnyHttpUrl, AwareDatetime, BaseModel, SecretStr, TypeAdapter
from sqlalchemy import event
from structlog import configure as _structlog_configure
from structlog import get_config as _structlog_config
from werkzeug.serving import make_server

from dlboard import models
from dlboard._telemetry import _sdk
from dlboard._telemetry.traces import TRACES, OtlpProtocol
from dlboard.plugins import BUILTIN_BACKEND, BUILTIN_CHARTS, LOCAL_AUTH
from dlboard.plugins.backend import artifact_purge_worker
from dlboard.plugins.data_stores import filesystem, postgres, s3, sqlite
from dlboard.plugins.data_stores._blob_store import BlobArtifactStore
from dlboard.plugins.data_stores.postgres import PostgresSettings, PostgresStore
from dlboard.plugins.data_stores.s3 import S3DownloadMode, S3Settings
from dlboard.plugins.data_stores.sqlite import SQLLiteStore
from dlboard.serve import SQLStoreBase, get_system_data_store
from dlboard.serve import app as build_app
from dlboard.serve._assets import DOM_JS
from dlboard.serve._backend import _auth, _sql
from dlboard.serve._backend._data_store import ARTIFACT_STORE
from dlboard.serve._backend._metric_frame import MetricFrame, MetricRow
from dlboard.serve._custodian import TaskContext, get_system_task_store, registered_tasks
from dlboard.serve._custodian._supervisor import CustodianSettings
from dlboard.serve._pages._experiment._panel_data import NO_STAMP, PanelData, WideHistory
from dlboard.serve._url import URL_JS
from dlboard.serve.telemetry import LOGS, METRICS, _instrument

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, MutableMapping, Sequence
    from wsgiref.types import InputStream, StartResponse, WSGIApplication, WSGIEnvironment

    from dash import Dash
    from flask.testing import FlaskClient
    from opentelemetry.proto.trace.v1.trace_pb2 import Span as WireSpan
    from playwright.sync_api import Page, Route

    from dlboard.models import PluginProtocol
    from dlboard.plugins.data_stores._blob_store import BlobBackend


def closing_responses(app: WSGIApplication) -> WSGIApplication:
    """
    `app`, with each response closed once it is done with, for a test to serve on werkzeug's own server.

    That server closes a response last, after draining what the client sent: if the client has already hung up (a
    browser abandoning an image's download as its page moves on), the drain fails first and the response, an artifact's
    open file, is left for the collector -- which reports it, as a `ResourceWarning`, in whichever test runs then (#425).
    Closed here as soon as it is all sent, or when the server lets go of it half-sent.
    """

    def serve(environ: WSGIEnvironment, start_response: StartResponse) -> Iterator[bytes]:
        response = app(environ, start_response)
        try:
            yield from response
        finally:
            if (close := getattr(response, "close", None)) is not None:
                close()

    return serve


class ScreenshotMode(StrEnum):
    """What the `screenshots`-marked tests do with the docs images (`--screenshots`)."""

    CHECK = "check"
    """Fail if a freshly rendered screenshot differs from the committed one."""

    UPDATE = "update"
    """Overwrite the committed screenshots with freshly rendered ones."""


class DurationTier(IntEnum):
    """
    How long a test takes, from its recorded duration in `test-durations.json`.

    Ordered so sorting runs the cheap tests first. Each member's name is also the marker it applies,
    so `-m huge` or `-m "not long"` selects by tier.
    """

    SHORT = 0
    MEDIUM = 1
    LONG = 2
    HUGE = 3

    @property
    def marker(self) -> pytest.MarkDecorator:
        """The pytest marker for this tier, registered in `pyproject.toml`."""
        return getattr(pytest.mark, self.name.lower())


settings.register_profile("dlboard", deadline=None, print_blob=True)
settings.load_profile("dlboard")
"""
Hypothesis draws new examples on every run, so the suite keeps looking for the case nobody thought of.

One it finds is saved to `.hypothesis/` and tried first by every later run in that checkout: CI's recheck of the failed
tests replays it, and `tools/flaky_check.py` files it as an edge case, with the example, rather than as a flaky test.
No deadline: a slow CI runner is not a bug.
"""

DURATIONS_PATH = Path(__file__).parents[1] / "test-durations.json"
"""Per-test wall time in seconds, from the last `--record-durations` run; committed so CI sorts the same way."""

MAX_HUGE_TESTS = 5
"""The most tests the suite may have in the `huge` tier; collection fails past it."""

_TIER_THRESHOLDS: tuple[tuple[float, DurationTier], ...] = (
    (60.0, DurationTier.HUGE),
    (30.0, DurationTier.LONG),
    (10.0, DurationTier.MEDIUM),
)
"""A test lands in the first tier whose threshold its duration exceeds, so 61s is huge and 30s is medium."""

_MEASURED = pytest.StashKey[dict[str, float]]()
"""This run's per-test wall time, summed over setup, call and teardown -- what `--record-durations` saves."""

COLLECTED_TESTS = pytest.StashKey[frozenset[str] | None]()
"""
Every test this run collected, before `-k`/`-m` deselect any -- or `None` if it collected only part of the suite.

Only a run that collected everything can tell a deleted test from one it just didn't look at, so only that run
prunes `test-durations.json` and checks it against the suite (`durations_test.py`).
"""

_DURATIONS = TypeAdapter(dict[str, float])


def _collected_whole_suite(session: pytest.Session) -> bool:
    """
    Whether this run collected every test: no paths of its own, nothing ignored, no `--lf`, no collection errors.

    `-k` and `-m` only deselect after collection, so a run filtered by them still collected everything.
    """
    config = session.config
    return (
        config.args_source is pytest.Config.ArgsSource.TESTPATHS
        and not config.getoption("ignore")
        and not config.getoption("ignore_glob")
        and not config.getoption("lf", default=False)
        and session.testsfailed == 0
    )


def load_durations() -> dict[str, float]:
    """The recorded durations, or nothing if no run has recorded any yet."""
    if not DURATIONS_PATH.exists():
        return {}
    return _DURATIONS.validate_json(DURATIONS_PATH.read_bytes())


def _tier_for(seconds: float) -> DurationTier:
    return next((tier for limit, tier in _TIER_THRESHOLDS if seconds > limit), DurationTier.SHORT)


def _order_by_tier(items: list[pytest.Item]) -> None:
    """
    Mark each item with its duration tier, fail if the huge tier is over its cap, then run short to huge.

    A test with no recorded duration counts as short, so a new test runs early until a
    `--record-durations` run has measured it.
    """
    durations = load_durations()
    tiers = {item.nodeid: _tier_for(durations.get(item.nodeid, 0.0)) for item in items}
    for item in items:
        item.add_marker(tiers[item.nodeid].marker)
    huge = [nodeid for nodeid, tier in tiers.items() if tier is DurationTier.HUGE]
    if len(huge) > MAX_HUGE_TESTS:
        msg = (
            f"{len(huge)} tests are in the huge tier (over 60s), past the cap of {MAX_HUGE_TESTS}: "
            f"{', '.join(huge)}. Speed them up or split them."
        )
        raise pytest.UsageError(msg)
    items.sort(key=lambda item: tiers[item.nodeid])


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register `--screenshots` (`docs_screenshots_test.py`) and `--record-durations` (`DURATIONS_PATH`)."""
    parser.addoption(
        "--screenshots",
        type=ScreenshotMode,
        choices=list(ScreenshotMode),
        default=None,
        help="Run the docs-screenshot tests: `check` against, or `update`, the images in docs/images.",
    )
    parser.addoption(
        "--record-durations",
        action="store_true",
        help="Save this run's per-test durations to test-durations.json, which tiers and orders later runs.",
    )
    parser.addoption(
        "--shard",
        type=Shard.parse,
        default=None,
        help="Run only the I-th of N shards of the selected tests (`2/3`), split by their recorded durations.",
    )


def split_into_shards(durations: Mapping[str, float], nodeids: Iterable[str], count: int) -> list[set[str]]:
    """
    `nodeids` in `count` shards of about the same recorded time: each, longest first, to the shard with the least so far.

    The same split every time for the same tests and durations, in every shard's run. A test with no recorded duration
    counts as taking none, so it lands in whichever shard has least then.
    """
    shards: list[set[str]] = [set() for _ in range(count)]
    loads = [0.0] * count
    for nodeid in sorted(nodeids, key=lambda nodeid: (-durations.get(nodeid, 0.0), nodeid)):
        least = min(range(count), key=lambda shard: (loads[shard], shard))
        shards[least].add(nodeid)
        loads[least] += durations.get(nodeid, 0.0)
    return shards


@dataclass(frozen=True)
class Shard:
    """`--shard I/N`: one of N runs that split the selected tests between them (CI's browser job, side by side)."""

    index: int
    """From 1."""
    count: int

    @classmethod
    def parse(cls, text: str) -> Shard:
        """`I/N`, as `--shard` is given."""
        index, _, count = text.partition("/")
        shard = cls(int(index), int(count))
        if not 1 <= shard.index <= shard.count:
            msg = f"--shard {text}: I must be between 1 and N"
            raise ValueError(msg)
        return shard

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config: pytest.Config, items: list[pytest.Item]) -> None:
        """Keep this shard's tests, of those `-m`/`-k` left, in the order they were in (short to huge)."""
        mine = split_into_shards(load_durations(), (item.nodeid for item in items), self.count)[
            self.index - 1
        ]
        config.hook.pytest_deselected(items=[item for item in items if item.nodeid not in mine])
        items[:] = [item for item in items if item.nodeid in mine]


def pytest_configure(config: pytest.Config) -> None:
    """Start an empty per-test duration tally for this run, and split it into shards if asked (`--shard`)."""
    config.stash[_MEASURED] = {}
    if (shard := config.getoption("--shard")) is not None:
        config.pluginmanager.register(shard, "dlboard-shard")


def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> None:
    """Add each phase's time (setup, call, teardown) to the test's total, for `--record-durations`."""
    measured = item.config.stash[_MEASURED]
    measured[item.nodeid] = measured.get(item.nodeid, 0.0) + call.duration


def pytest_sessionfinish(session: pytest.Session) -> None:
    """
    Merge this run's durations into `DURATIONS_PATH`, keeping tests this run didn't run.

    A run that collected the whole suite also drops the tests that no longer exist.
    """
    if not session.config.getoption("--record-durations"):
        return
    durations = load_durations() | session.config.stash[_MEASURED]
    collected = session.config.stash.get(COLLECTED_TESTS, None)
    if collected is not None:
        durations = {nodeid: seconds for nodeid, seconds in durations.items() if nodeid in collected}
    DURATIONS_PATH.write_bytes(_DURATIONS.dump_json(dict(sorted(durations.items())), indent=2) + b"\n")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    session: pytest.Session, config: pytest.Config, items: list[pytest.Item]
) -> None:
    """
    Note what was collected, mark `browser` what needs one, then keep the docs-screenshot tests in runs of their own.

    `tryfirst` so `COLLECTED_TESTS` is taken, and the `browser` mark given, before `-k`/`-m` deselect anything. A test
    that uses Playwright's `page` (`script_page` included) needs a browser whether or not its module says so. The
    screenshots' images depend on the whole database (the home page lists every project), so a run that asks for
    screenshots renders them in a process that ran nothing else.
    """
    config.stash[COLLECTED_TESTS] = (
        frozenset(item.nodeid for item in items) if _collected_whole_suite(session) else None
    )
    for item in items:
        if not isinstance(item, pytest.Function) or "page" not in item.fixturenames:
            continue
        # A test parametrized over a `page` of its own (a page number) has no browser.
        if not hasattr(item, "callspec") or "page" not in item.callspec.params:
            item.add_marker(pytest.mark.browser)
    _order_by_tier(items)
    screenshots_requested: bool = config.getoption("--screenshots") is not None
    if screenshots_requested:
        deselected = [item for item in items if item.get_closest_marker("screenshots") is None]
        config.hook.pytest_deselected(items=deselected)
        items[:] = [item for item in items if item not in deselected]
        return
    skip = pytest.mark.skip(reason="docs screenshots are rendered by CI; pass --screenshots=check|update")
    for item in items:
        if item.get_closest_marker("screenshots") is not None:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def screenshot_mode(request: pytest.FixtureRequest) -> ScreenshotMode:
    """The `--screenshots` mode this run was started with."""
    return cast("ScreenshotMode", request.config.getoption("--screenshots"))


class StoreBackend(StrEnum):
    """Which database the `store`/`backend_server` fixtures are backed by (see `store_backend`)."""

    SQLITE = "sqlite"
    POSTGRES = "postgres"


EVERY_STORE_BACKEND: list[Any] = [
    StoreBackend.SQLITE,
    pytest.param(StoreBackend.POSTGRES, marks=pytest.mark.postgres),
]
"""
`params` for a module's own `store_backend` override, to run its tests against every backend:

    @pytest.fixture(params=EVERY_STORE_BACKEND)
    def store_backend(request: pytest.FixtureRequest) -> StoreBackend:
        return request.param
"""


def pulled(image: str, attempts: int = 4) -> str:
    """
    `image`, once Docker has it, pulling it with retries first.

    A container fixture is session-scoped, so one failed pull errors the first test that asks for it, and the flaky-test
    check then blames that test (#629: `ImageNotFound` right after a pull on a CI runner). testcontainers pulls only an
    image that isn't there yet, so pulling it here first leaves it nothing to pull.
    """
    import docker
    from docker.errors import APIError

    client = docker.from_env()
    for attempt in range(attempts):
        try:
            client.images.pull(image)
        except APIError:
            if attempt == attempts - 1:
                raise
            time.sleep(2**attempt)
        else:
            break
    return image


@pytest.fixture(scope="session")
def postgres_server() -> Iterator[PostgresSettings]:
    """A real Postgres in a throwaway container (needs Docker), started once per test session."""
    from testcontainers.community.postgres import (
        PostgresContainer,
    )

    with PostgresContainer(
        pulled("postgres:17-alpine"), username="dlboard", password="dlboard", dbname="dlboard"
    ) as pg:
        yield PostgresSettings(
            host=pg.get_container_host_ip(),
            port=pg.get_exposed_port(5432),
            database="dlboard",
            user="dlboard",
            password=SecretStr("dlboard"),
            sslmode="disable",
        )


@pytest.fixture
def postgres_settings(postgres_server: PostgresSettings) -> Iterator[PostgresSettings]:
    """Settings for a fresh, empty schema of its own in the session's Postgres, dropped afterwards."""
    settings = postgres_server.model_copy(update={"db_schema": f"test_{uuid.uuid4().hex[:12]}"})
    yield settings
    admin = sa.create_engine("postgresql+psycopg://", connect_args=postgres_server.libpq_connect_args())
    with admin.begin() as conn:
        conn.execute(sa.schema.DropSchema(settings.db_schema, cascade=True, if_exists=True))
    admin.dispose()


@pytest.fixture
def store_backend() -> StoreBackend:
    """sqlite, unless a module overrides this to run against every backend (see `EVERY_STORE_BACKEND`)."""
    return StoreBackend.SQLITE


class ArtifactBackend(StrEnum):
    """Which `BlobBackend` the `artifact_backend`-parametrized fixtures are backed by."""

    FILESYSTEM = "filesystem"
    S3 = "s3"


EVERY_ARTIFACT_BACKEND: list[Any] = [
    ArtifactBackend.FILESYSTEM,
    pytest.param(ArtifactBackend.S3, marks=pytest.mark.s3),
]
"""
`params` for a module's own `artifact_backend` override, to run its tests against every backend:

    @pytest.fixture(params=EVERY_ARTIFACT_BACKEND)
    def artifact_backend(request: pytest.FixtureRequest) -> ArtifactBackend:
        return request.param
"""


@pytest.fixture(scope="session")
def s3_test_server() -> Iterator[S3Settings]:
    """
    A real S3-protocol endpoint in a throwaway container (needs Docker), started once per session.

    LocalStack's S3 emulation, not MinIO: MinIO's own container images now require a Docker
    Hub/quay.io login, which a public CI runner doesn't have. Either way, this exercises the exact
    same `S3Blobs` code path a real MinIO/VAST deployment would -- a non-AWS `endpoint_url`, with
    path-style addressing (`addressing_style="path"`), both settings that matter equally for any
    S3-protocol store that isn't AWS itself.
    """
    from testcontainers.community.localstack import LocalStackContainer

    bucket = "dlboard-test"
    with LocalStackContainer(pulled("localstack/localstack:2.0.1")) as localstack:
        localstack.get_client("s3").create_bucket(
            Bucket=bucket, CreateBucketConfiguration={"LocationConstraint": localstack.region_name}
        )
        yield S3Settings(
            bucket=bucket,
            endpoint_url=AnyHttpUrl(localstack.get_url()),
            access_key_id="testcontainers-localstack",
            secret_access_key=SecretStr("testcontainers-localstack"),
            region=localstack.region_name,
            addressing_style="path",
            verify_tls=False,
        )


@pytest.fixture
def s3_settings(s3_test_server: S3Settings) -> S3Settings:
    """Settings for a fresh prefix of its own in the session's S3 test bucket."""
    return s3_test_server.model_copy(update={"prefix": f"test-{uuid.uuid4().hex[:12]}"})


@pytest.fixture
def artifact_backend() -> ArtifactBackend:
    """Filesystem, unless a module overrides this to run against every backend (see `EVERY_ARTIFACT_BACKEND`)."""
    return ArtifactBackend.FILESYSTEM


@pytest.fixture
def s3_download_mode(request: pytest.FixtureRequest) -> S3DownloadMode:
    """
    `backend_server`'s S3 branch proxies by default.

    A test parametrizes `s3_download_mode` indirectly (`@pytest.mark.parametrize("s3_download_mode",
    [S3DownloadMode.PRESIGN], indirect=True)`) to exercise presigning instead.
    """
    return cast("S3DownloadMode", getattr(request, "param", S3DownloadMode.PROXY))


@pytest.fixture
def blob_backend(
    artifact_backend: ArtifactBackend, tmp_path: Path, request: pytest.FixtureRequest
) -> BlobBackend:
    """A throwaway `BlobBackend` for a single test, backed by `artifact_backend`."""
    match artifact_backend:
        case ArtifactBackend.FILESYSTEM:
            return filesystem.FSBlobs(tmp_path)
        case ArtifactBackend.S3:
            return s3.S3Blobs(request.getfixturevalue("s3_settings"))


type MakeBlobStore = Callable[[BlobBackend, int], BlobArtifactStore]
"""What `make_blob_store` yields: build a store on a backend, holding up to the given number of unfinished uploads."""


@pytest.fixture
def make_blob_store(tmp_path: Path) -> Iterator[MakeBlobStore]:
    """
    `BlobArtifactStore.get_or_create` for one test, disposing every store it made once the test ends.

    Every store a test makes shares the test's staging directory, as a server's processes do: one takes over what another
    left. Each store runs a write-worker process (about 115 MB). One a test forgets to dispose lives on for
    the rest of the session, and enough of them slow a whole-suite run until browser tests time out.
    """
    made: list[BlobArtifactStore] = []

    def make(backend: BlobBackend, store_q_size: int) -> BlobArtifactStore:
        made.append(BlobArtifactStore.get_or_create(backend, store_q_size, tmp_path / "staging"))
        return made[-1]

    yield make
    for artifact_store in made:
        artifact_store.dispose()


@pytest.fixture
def store(
    store_backend: StoreBackend, tmp_path: Path, request: pytest.FixtureRequest
) -> Iterator[SQLStoreBase[Any]]:
    """A throwaway store for a single test, backed by `store_backend`."""
    match store_backend:
        case StoreBackend.SQLITE:
            yield SQLLiteStore(tmp_path / "test.sqlite")
        case StoreBackend.POSTGRES:
            postgres = PostgresStore(request.getfixturevalue("postgres_settings"))
            yield postgres
            postgres.dispose()


def seed_runs(store: SQLStoreBase[Any], runs: Iterable[models.NewRun]) -> list[models.RunId]:
    """
    Insert `runs` in one statement per thousand, returning their ids in order.

    For a test that needs many runs as a backdrop (a thousand neighbours): `create_run` is three transactions each (the
    deleted check, the insert, the experiment's revision), and over a database that is a round trip and a commit apiece.
    It does not bump the experiment's revision, so a test that reads that makes its runs with `create_run`.
    """
    table = store.tables[models.Run]
    rows = [_sql.row_values(run) for run in runs]
    ids: list[models.RunId] = []
    with store._engine.begin() as conn:  # noqa: SLF001 -- the store has no bulk insert that returns the ids
        for start in range(0, len(rows), _SEED_CHUNK):
            chunk = [
                {k: v for k, v in row.items() if k != _sql.ID_KEY}
                for row in rows[start : start + _SEED_CHUNK]
            ]
            ids.extend(conn.execute(sa.insert(table).values(chunk).returning(table.c[_sql.ID_KEY])).scalars())
    return ids


_SEED_CHUNK = 1000
"""Rows per `seed_runs` statement: under every driver's cap on bind parameters at a run's dozen columns."""


def experiment_on(page: Page) -> models.ExperimentId:
    """The experiment whose page is open, off its address."""
    return models.ExperimentId(int(urlsplit(page.url).path.rstrip("/").rsplit("/", 1)[-1]))


def logged_steps(
    run: models.Run,
    *metrics: Mapping[str, float | None],
    first_step: int = 0,
    at: AwareDatetime | None = None,
) -> list[models.LoggedMetrics]:
    """What `run` logs at consecutive steps, one of `metrics` each, `at` a time (now, unless given)."""
    return [
        models.LoggedMetrics(
            experiment_id=run.experiment_id,
            run_id=run.id,
            step=step,
            metrics=dict(logged),
            timestamp_utc=at or pendulum.now(pendulum.UTC),
        )
        for step, logged in enumerate(metrics, first_step)
    ]


@pytest.fixture
def experiment_id(store: SQLStoreBase[Any]) -> models.ExperimentId:
    """A freshly created project/experiment pair, returning the experiment's id."""
    project = store.create_project(models.NewProject(name="p", description="d"))
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id))
    return experiment.id


@pytest.fixture
def _plain_artifact_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Make artifact download URLs plain `/artifact/<id>` paths, with no running Dash app.

    `relative_path` reads Dash's process-global config, which only exists once some test has built a
    `Dash` app -- so a test that builds artifact URLs without one passes or fails by test order.
    """
    monkeypatch.setattr("dlboard.serve._backend._artifact_download.relative_path", str)


class Statement(NamedTuple):
    """One statement as the database was sent it, with the parameters bound to it."""

    sql: str
    parameters: Any


@contextmanager
def recorded_statements(target: sa.Engine | sa.Connection) -> Generator[list[Statement]]:
    """
    The statements `target` sends the database for the length of the block, as a list that fills as they are sent.

    SQLite's own start of a transaction (`BEGIN`) is no query, so it is left out.
    """
    statements: list[Statement] = []

    def record(_conn: sa.Connection, _cursor: object, sql: str, parameters: Any, *_: object) -> None:  # noqa: ANN401
        if not sql.startswith("BEGIN"):
            statements.append(Statement(sql, parameters))

    event.listen(target, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(target, "before_cursor_execute", record)


@dataclass
class Clock:
    """A stopped `pendulum.now`, moved on only by however much a test has `advance`d it."""

    at: pendulum.DateTime = field(default_factory=lambda: pendulum.now(pendulum.UTC))

    def advance(self, **by: float) -> None:
        """Move the clock on, e.g. `advance(days=8)`."""
        self.at += pendulum.duration(**by)

    def now(self, tz: str | pendulum.Timezone | None = None) -> pendulum.DateTime:
        """The time it says, in `tz` (local time, as `pendulum.now`, if `None`)."""
        return self.at.in_timezone(tz if tz is not None else pendulum.local_timezone())


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """
    A stopped clock a test moves on, for what waits on time (a lease running out, a work item coming due).

    `pendulum.now` is replaced, not travelled: pendulum's own time travel needs its optional `test` extra. Everything in
    dlboard reads the time through `pendulum.now`, so this is the time it sees. Stopped, so that a test does not rely on
    the machine's clock only ever moving on: a synced one (WSL's, NTP's) steps back a second now and then.
    """
    clock = Clock()
    monkeypatch.setattr(pendulum, "now", clock.now)
    return clock


@pytest.fixture
def admin(store: SQLStoreBase[Any]) -> models.User:
    """The bootstrap admin -- the first user any fresh store creates gets `Scope.ALL`."""
    return store.get_or_create_user(models.Principal.unverified("admin"))


@pytest.fixture
def sign_in_as(store: SQLStoreBase[Any]) -> Iterator[Callable[[str], models.User]]:
    """
    Make `get_current_user()` resolve to `username` for the rest of this test, outside a real Dash app.

    Pushes a bare Flask request context for the whole test and binds the user to it, exactly as the
    request gate does for a real request. Call the returned setter again with a different name to
    switch identities mid-test (e.g. to simulate two different people editing the same page).
    """
    with Flask(__name__).test_request_context():

        def _sign_in(username: str) -> models.User:
            user = store.get_or_create_user(models.Principal.unverified(username))
            _auth.bind_current_user(user)
            return user

        yield _sign_in


class EntityChain(typing.NamedTuple):
    """IDs for a project -> experiment -> run(-> artifact) chain, for tests that need real rows."""

    project_id: models.ProjectId
    experiment_id: models.ExperimentId
    run_id: models.RunId
    artifact_id: int | None


def create_entity_chain(store: SQLStoreBase[Any], *, artifact: bool = False) -> EntityChain:
    """
    Create a project/experiment/run, and optionally one artifact.

    For tests exercising cascade/soft-delete/audit-log/purge behavior that need a real row at
    each level rather than caring about any of their particular names or content.
    """
    project = store.create_project(models.NewProject(name="p", description="d"))
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id))
    run = store.create_run(models.NewRun(experiment_id=experiment.id))
    artifact_id = None
    if artifact:
        store.log_artifact_refs(
            [
                models.Artifact(
                    key="img",
                    fname="i.png",
                    run_id=run.id,
                    experiment_id=experiment.id,
                    step=0,
                    ref="ref://a",
                )
            ]
        )
        (logged,) = list(store.fetch_artifacts(experiment_id=experiment.id, run_ids=None))
        assert logged.id is not None
        artifact_id = logged.id
    return EntityChain(project.id, experiment.id, run.id, artifact_id)


def builtin_chart_types() -> list[type[models.ChartType[Any, Any, Any]]]:
    """Every chart type `BUILTIN_CHARTS` registers: those its modules define, by name."""
    found = {
        cls
        for chart in BUILTIN_CHARTS
        for _, cls in inspect.getmembers(chart, inspect.isclass)
        if issubclass(cls, models.ChartType) and not inspect.isabstract(cls)
    }
    return sorted(found, key=lambda chart_type: chart_type.name)


def dispose_stores(app: Dash) -> None:
    """
    Release `app`'s storage: its database pool, and its artifact store's worker process if it has one.

    Every test that builds its own app needs this -- a filesystem/S3 artifact store spawns a worker
    process per app, and enough leaked ones slow the rest of the session to a crawl.
    """
    data_store = get_system_data_store(app)
    if isinstance(data_store, SQLStoreBase):
        data_store.dispose()
    artifact_store = ARTIFACT_STORE.find(app)
    if isinstance(artifact_store, BlobArtifactStore):
        artifact_store.dispose()


def run_task(app: Dash, name: StrEnum) -> None:
    """One run of `app`'s registered background task `name`, at full speed, as the custodian (which tests never start) would."""
    (task,) = [t for t in registered_tasks(app) if t.name == name]
    tasks = get_system_task_store(app)
    tasks.ensure_tasks([name])
    task.run_once(
        TaskContext(
            app,
            task,
            tasks,
            "test",
            threading.Event(),
            duty_cycle=1.0,
            claim_for=pendulum.duration(minutes=5),
            backoff=CustodianSettings().backoff,
        )
    )


class BackendServer(typing.NamedTuple):
    """A live dlboard backend's URL, plus a store reading the same database it writes to."""

    url: str
    store: SQLStoreBase[Any]


@pytest.fixture
def backend_server(
    store_backend: StoreBackend,
    artifact_backend: ArtifactBackend,
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> Iterator[BackendServer]:
    """
    A real dlboard backend (storage + REST routes, no charts) on a background thread.

    Metadata storage is on `store_backend`, artifact (blob) storage is on `artifact_backend` --
    independent axes, since `DataStore` and `ArtifactStore` are entirely separate plugins.

    Deliberately leaves out `BUILTIN_CHARTS`: chart plugins register into a process-global registry
    that rejects a second registration, so only one app per pytest process may include them
    (`browser_test.py`'s). Everything this fixture builds can be built any number of times.
    """
    monkeypatch = pytest.MonkeyPatch()
    store: SQLStoreBase[Any]
    metadata_plugin: PluginProtocol
    match store_backend:
        case StoreBackend.SQLITE:
            monkeypatch.setenv("DLBOARD_SQLITE_LOCATION", str(tmp_path / "test.sqlite"))
            metadata_plugin, store = sqlite, SQLLiteStore(tmp_path / "test.sqlite")
        case StoreBackend.POSTGRES:
            settings: PostgresSettings = request.getfixturevalue("postgres_settings")
            for name, value in settings.model_dump(
                include={"host", "port", "database", "user", "db_schema"}
            ).items():
                monkeypatch.setenv(f"DLBOARD_POSTGRES_{name.upper()}", str(value))
            monkeypatch.setenv(
                "DLBOARD_POSTGRES_PASSWORD", settings.password.get_secret_value() if settings.password else ""
            )
            monkeypatch.setenv("DLBOARD_POSTGRES_SSLMODE", settings.sslmode)
            metadata_plugin, store = postgres, PostgresStore(settings)
    artifact_plugin: PluginProtocol
    match artifact_backend:
        case ArtifactBackend.FILESYSTEM:
            monkeypatch.setenv("DLBOARD_ARTIFACT_STORE_LOCATION", str(tmp_path / "artifacts"))
            artifact_plugin = filesystem
        case ArtifactBackend.S3:
            s3_config: S3Settings = request.getfixturevalue("s3_settings")
            for name, value in s3_config.model_dump(
                include={
                    "bucket",
                    "prefix",
                    "endpoint_url",
                    "access_key_id",
                    "addressing_style",
                    "verify_tls",
                }
            ).items():
                monkeypatch.setenv(f"DLBOARD_S3_{name.upper()}", str(value))
            monkeypatch.setenv(
                "DLBOARD_S3_SECRET_ACCESS_KEY",
                s3_config.secret_access_key.get_secret_value() if s3_config.secret_access_key else "",
            )
            download_mode = cast("S3DownloadMode", request.getfixturevalue("s3_download_mode"))
            monkeypatch.setenv("DLBOARD_S3_DOWNLOAD_MODE", download_mode.value)
            monkeypatch.setenv("DLBOARD_S3_STAGING_DIR", str(tmp_path / "s3-staging"))
            artifact_plugin = s3
    try:
        app = build_app(
            [metadata_plugin, artifact_plugin, artifact_purge_worker, *LOCAL_AUTH, *BUILTIN_BACKEND]
        )
    finally:
        monkeypatch.undo()
    server = make_server("127.0.0.1", 0, closing_responses(app.server))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield BackendServer(f"http://127.0.0.1:{server.server_port}", store)
    finally:
        server.shutdown()
        thread.join()
        store.dispose()
        dispose_stores(app)


@pytest.fixture
def telemetry(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """
    A test that switches telemetry on: set `DLBOARD_TELEMETRY_*` on the yielded `monkeypatch`.

    The per-process singletons remember what they found (including "off") for the life of the
    process, so they are closed before and after to rebuild from the test's environment.
    """
    METRICS.close()
    LOGS.close()
    TRACES.close()
    yield monkeypatch
    METRICS.close()
    LOGS.close()
    TRACES.close()


@pytest.fixture
def span_exporter(telemetry: pytest.MonkeyPatch) -> Iterator[InMemorySpanExporter]:
    """
    Tracing on in this process, with every finished span collected in memory (`flush()` makes sure it has been).

    Only this process's: a spawned one exports over OTLP to wherever `OTEL_EXPORTER_OTLP_ENDPOINT` says. Libraries
    a server instruments are un-instrumented afterwards, since that is process-wide.
    """
    exporter = InMemorySpanExporter()
    telemetry.setenv("DLBOARD_TELEMETRY_TRACES", "true")
    telemetry.setattr(_sdk, "make_exporter", lambda: exporter)
    _sdk.resource.cache_clear()  # one identity per process, remembered: a test starts over
    yield exporter
    _instrument.uninstrument_libraries()


@dataclass(frozen=True)
class OneFrame:
    """A panel's `ChartFrames` that hands every chart the same frame: for a test that builds what a chart is drawn from."""

    frame: pd.DataFrame

    def for_chart(self, chart: models.ChartInstance[Any, Any]) -> pd.DataFrame:  # noqa: ARG002
        """The one frame, whichever chart asks."""
        return self.frame

    def wide_history(self, chart: models.ChartInstance[Any, Any]) -> WideHistory | None:  # noqa: ARG002
        """Never too wide: the frame is the test's own."""
        return None

    def stamp(self, chart: models.ChartInstance[Any, Any]) -> str:  # noqa: ARG002
        """None: the frame was read from no store."""
        return NO_STAMP


def panel_data_of(wide: pd.DataFrame) -> PanelData:
    """
    What a panel reads of a store that holds `wide`: every metric whole, every hyperparameter, and the runs' names.

    `wide` has a row per run and step, a column per metric, `hparam__` columns and a `run_name`, as a chart's frame does,
    so a test can say what was logged as the frame it expects and have each chart framed from it as the page would.
    """
    hparams = [c for c in wide.columns if c.startswith(models.HPARAM_COLUMN_PREFIX)]
    names = [c for c in wide.columns if c == models.RUN_NAME_COLUMN]
    metrics = [c for c in wide.columns if c not in models.NO_DATA_COLUMNS and c not in hparams]
    logged = wide.melt(id_vars=["run_id", "step"], value_vars=metrics, var_name="key").dropna(
        subset=["value"]
    )
    rows = logged.assign(timestamp_utc="2026-01-01T00:00:00+00:00")[
        ["run_id", "step", "key", "value", "timestamp_utc"]
    ]
    whole = MetricFrame.from_rows(map(MetricRow._make, rows.itertuples(index=False, name=None)))
    return PanelData(
        # A series short enough to read whole is not cut into slices.
        metrics={
            models.MetricReduction.HISTORY: whole,
            models.MetricReduction.SLICED: whole,
            models.MetricReduction.NEWEST_RUNS: whole,
        },
        artifacts=pd.DataFrame(),
        hparams=wide[["run_id", *hparams]].drop_duplicates("run_id") if hparams else pd.DataFrame(),
        histograms=pd.DataFrame(),
        series={},
        run_names=wide[["run_id", *names]].drop_duplicates("run_id") if names else pd.DataFrame(),
    )


type OtlpReceiver = Callable[[str, bytes], None]
"""What a stub collector hands each export request it is sent: the HTTP path of its signal (`/v1/traces`), and its bytes."""


@contextmanager
def otlp_collector(protocol: OtlpProtocol, receive: OtlpReceiver) -> Generator[str]:
    """
    A stub OTLP collector listening here over `protocol`, answering every request with success: yields its endpoint.

    Each request reaches `receive` the same whichever the protocol: a gRPC one serialized, under its signal's HTTP path.
    """
    match protocol:
        case OtlpProtocol.HTTP_PROTOBUF | OtlpProtocol.HTTP_JSON:

            def serve(environ: WSGIEnvironment, start_response: StartResponse) -> list[bytes]:
                stream: InputStream = environ["wsgi.input"]
                receive(environ["PATH_INFO"], stream.read(int(environ["CONTENT_LENGTH"])))
                start_response("200 OK", [("Content-Type", "application/x-protobuf")])
                return [b""]

            server = make_server("127.0.0.1", 0, serve)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}"
            finally:
                server.shutdown()
                thread.join()
        case OtlpProtocol.GRPC:
            with _grpc_collector(receive) as port:
                yield f"http://127.0.0.1:{port}"


@contextmanager
def _grpc_collector(receive: OtlpReceiver) -> Generator[int]:
    """The OTLP/gRPC trace, metrics and logs services, each keeping what it is sent: yields the port they listen on."""
    from concurrent.futures import ThreadPoolExecutor

    import grpc
    from opentelemetry.proto.collector.logs.v1 import logs_service_pb2, logs_service_pb2_grpc
    from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2, metrics_service_pb2_grpc
    from opentelemetry.proto.collector.trace.v1 import trace_service_pb2, trace_service_pb2_grpc

    class Traces:
        def Export(  # noqa: N802 -- the name the generated gRPC service calls
            self, request: trace_service_pb2.ExportTraceServiceRequest, context: object
        ) -> trace_service_pb2.ExportTraceServiceResponse:
            del context
            receive("/v1/traces", request.SerializeToString())
            return trace_service_pb2.ExportTraceServiceResponse()

    class Metrics:
        def Export(  # noqa: N802 -- the name the generated gRPC service calls
            self, request: metrics_service_pb2.ExportMetricsServiceRequest, context: object
        ) -> metrics_service_pb2.ExportMetricsServiceResponse:
            del context
            receive("/v1/metrics", request.SerializeToString())
            return metrics_service_pb2.ExportMetricsServiceResponse()

    class Logs:
        def Export(  # noqa: N802 -- the name the generated gRPC service calls
            self, request: logs_service_pb2.ExportLogsServiceRequest, context: object
        ) -> logs_service_pb2.ExportLogsServiceResponse:
            del context
            receive("/v1/logs", request.SerializeToString())
            return logs_service_pb2.ExportLogsServiceResponse()

    server = grpc.server(ThreadPoolExecutor(max_workers=4))
    trace_service_pb2_grpc.add_TraceServiceServicer_to_server(Traces(), server)
    metrics_service_pb2_grpc.add_MetricsServiceServicer_to_server(Metrics(), server)
    logs_service_pb2_grpc.add_LogsServiceServicer_to_server(Logs(), server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        yield port
    finally:
        server.stop(grace=None)


def otlp_protocol(request: pytest.FixtureRequest) -> OtlpProtocol:
    """The protocol a test parametrizes a collector fixture with (`indirect=True`), else OTLP/HTTP."""
    return cast("OtlpProtocol", getattr(request, "param", OtlpProtocol.HTTP_PROTOBUF))


@dataclass
class OtlpTraces:
    """An OTLP collector's view of traces: every span any process exported to it, as the wire format has them."""

    spans: list[WireSpan] = field(default_factory=list)

    def receive(self, path: str, body: bytes) -> None:
        """Keep the spans of one export request."""
        if path == "/v1/traces":
            for resource_spans in ExportTraceServiceRequest.FromString(body).resource_spans:
                for scope_spans in resource_spans.scope_spans:
                    self.spans.extend(scope_spans.spans)


@pytest.fixture
def otlp_traces(telemetry: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Iterator[OtlpTraces]:
    """
    Tracing on, in this process and every one it spawns, exporting to a collector listening here.

    For a test that needs a spawned process's spans, which `span_exporter` cannot collect. Spans are exported every
    0.2s (the standard `OTEL_BSP_SCHEDULE_DELAY`), so a test polls for what it expects instead of waiting on a flush.
    Over OTLP/HTTP, unless a test parametrizes it with another protocol (`indirect=True`).
    """
    collector = OtlpTraces()
    protocol = otlp_protocol(request)
    with otlp_collector(protocol, collector.receive) as endpoint:
        telemetry.setenv("DLBOARD_TELEMETRY_TRACES", "true")
        telemetry.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", endpoint)
        telemetry.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", protocol.value)
        telemetry.setenv("OTEL_BSP_SCHEDULE_DELAY", "200")
        yield collector
        _instrument.uninstrument_libraries()


def scraped_total(scrape: str, name: str, **labels: str) -> float:
    """The summed value of the samples called `name` in a Prometheus `scrape` whose labels include `labels`."""
    return sum(
        sample.value
        for family in text_string_to_metric_families(scrape)
        for sample in family.samples
        if sample.name == name and labels.items() <= sample.labels.items()
    )


def props(component: object) -> dict[str, Any]:
    """
    Extract a rendered Dash component's props.

    dash-mantine-components ships no py.typed marker, so its component attrs are Unknown to
    pyrefly regardless of how this is typed.
    """
    return cast("Any", component).to_plotly_json()["props"]


def find_props(component: Any, target_id: object) -> dict[str, Any] | None:  # noqa: ANN401
    """Depth-first search a dash component tree for the props of a node with `target_id`."""
    if isinstance(component, list):
        for item in cast("list[Any]", component):
            found = find_props(item, target_id)
            if found is not None:
                return found
        return None
    if not hasattr(component, "to_plotly_json"):
        return None
    component_props = props(component)
    if component_props.get("id") == target_id:
        return component_props
    children = component_props.get("children")
    return find_props(children, target_id) if children is not None else None


def find_all_props(component: Any, matches: Callable[[dict[str, Any]], bool]) -> list[dict[str, Any]]:  # noqa: ANN401
    """The props of every node in a dash component tree whose props `matches`, depth-first and parents first."""
    if isinstance(component, list):
        return [found for item in cast("list[Any]", component) for found in find_all_props(item, matches)]
    if not hasattr(component, "to_plotly_json"):
        return []
    component_props = props(component)
    return [
        *([component_props] if matches(component_props) else []),
        *find_all_props(component_props.get("children"), matches),
    ]


def make_fake_chart(
    chart_name: str, params_type: type[BaseModel]
) -> type[models.ChartType[typing.Any, pd.DataFrame, dict[str, object]]]:
    """
    Build a minimal registrable `ChartType` around `params_type`.

    Only the description of the settings is under test wherever this is
    used, so `render` and `data_request` are no-ops: just enough to satisfy
    `ChartType`'s abstract interface.
    """

    class _Fake(models.ChartType[typing.Any, pd.DataFrame, dict[str, object]], frozen=True, extra="forbid"):
        name: typing.ClassVar[str] = chart_name

        @classmethod
        @typing.override
        def parameter_type(cls) -> type[BaseModel]:
            return params_type

        @classmethod
        @typing.override
        def render(cls, parameters: BaseModel, dataframe: pd.DataFrame) -> dict[str, object]:
            return {}

        @classmethod
        @typing.override
        def data_request(cls, parameters: BaseModel) -> models.DataRequest:
            return models.DataRequest()

        @classmethod
        @typing.override
        def natural_width(cls, parameters: BaseModel) -> int:
            return 400

        @classmethod
        @typing.override
        def field_column_kinds(cls) -> dict[str, models.ColumnKind]:
            return {}

    return _Fake


@pytest.fixture(autouse=True)
def _runs_record_nothing_of_the_test_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    A run a test starts logs only what the test logs: not the checkout's diff, its system metrics or the suite's console.

    Otherwise what a test's run logs would depend on whether the tree is clean (one more artifact, queued as the run
    starts); a sampler's thread, and a capture wrapped over pytest's own `sys.stdout`, would outlive a test that abandons
    its run rather than finishing it. The tests of each (`context_test.py`, `system_test.py`, `console_test.py`, and the
    end-to-end ones that turn one on) ask for it with settings of their own.
    """
    monkeypatch.setenv("DLBOARD_CONTEXT_DIFF", "false")
    monkeypatch.setenv("DLBOARD_SYSTEM_METRICS_ENABLED", "false")
    monkeypatch.setenv("DLBOARD_CONSOLE_ENABLED", "false")


@pytest.fixture(autouse=True)
def _no_chart_fails_to_render(request: pytest.FixtureRequest) -> Iterator[None]:
    """
    Fail a test in which a chart logs that it failed to render, unless the test means to break a chart.

    A chart that fails shows an error alert rather than raising, so nothing else would notice. A processor is added just before
    the renderer, so the log still prints as it did; the server runs in this process, so its threads are seen too.
    """
    failed: list[str] = []

    def _note_failed_renders(
        _logger: object, _method: str, event_dict: MutableMapping[str, Any]
    ) -> MutableMapping[str, Any]:
        if "Failed to render" in str(event_dict.get("event", "")):
            failed.append(str(event_dict["event"]))
        return event_dict

    processors = _structlog_config()["processors"]
    _structlog_configure(processors=[*processors[:-1], _note_failed_renders, processors[-1]])
    try:
        yield
    finally:
        _structlog_configure(processors=processors)
    if failed and request.node.get_closest_marker("expects_chart_render_failure") is None:
        pytest.fail(f"a chart failed to render: {failed[0]}")


# A real `dlboard serve` in a test: a port to give it, a wait for it, and a certificate for it.

DEADLINE_S = 20.0
"""How long a server gets to do what a test waits for (start, beat, serve a new certificate) on a loaded machine."""

_KEY_PASSWORD = "pass:key-password"

needs_openssl = pytest.mark.skipif(
    shutil.which("openssl") is None, reason="makes its certificates with openssl"
)


def free_port() -> int:
    """A port no one on this machine listens on now."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        _, port = cast("tuple[str, int]", s.getsockname())
        return port


def until[T](what: str, check: Callable[[], T | None], timeout: float = DEADLINE_S) -> T:
    """What `check` returns once it returns something, polled; the test fails naming `what` if it never does."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if (found := check()) is not None:
            return found
        time.sleep(0.2)
    pytest.fail(f"timed out waiting for {what}")


class Key(Enum):
    """How the key `make_certificate` writes is kept."""

    PLAIN = "plain"
    ENCRYPTED = "encrypted"
    """With a password, as OpenSSL writes one: what Granian can't load."""


def make_certificate(directory: Path, key: Key = Key.PLAIN) -> tuple[Path, Path]:
    """A self-signed certificate for 127.0.0.1, and its key, made with `openssl`."""
    directory.mkdir(exist_ok=True)
    cert, key_file = directory / "cert.pem", directory / "key.pem"
    encrypted = key is Key.ENCRYPTED
    for command in (
        [
            *("openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256"),
            *("-out", str(key_file)),
            *(("-aes-256-cbc", "-pass", _KEY_PASSWORD) if encrypted else ()),
        ],
        [
            *("openssl", "req", "-x509", "-key", str(key_file), "-out", str(cert), "-days", "1"),
            *("-subj", "/CN=dlboard", "-addext", "subjectAltName=IP:127.0.0.1"),
            *(("-passin", _KEY_PASSWORD) if encrypted else ()),
        ],
    ):
        subprocess.run(command, check=True, capture_output=True)
    return cert, key_file


@pytest.fixture(scope="session", autouse=True)
def set_liveupdate_interval() -> Generator[None, None, None]:
    """
    Adjust interval to 2 seconds so tests execute fast.

    `LiveUpdateSettings` is instantiated once, at `serve/_pages/experiment.py`'s own first
    import -- which (via `app.py`'s deferred page import) happens inside this very `build_app`
    call, so this env var only has to be set before that, not for the whole test session.

    Down from its 30s production default so the live-update browser tests don't need multi-poll
    patience just to observe one tick.
    """
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setenv("DLBOARD_POLL_INTERVAL_MS", "2000")
        yield
    finally:
        monkeypatch.undo()


NO_UPDATE: typing.Final = {"noUpdate": True}
"""What `ScriptPage` stubs `window.dash_clientside.no_update` as, and so what a script returning it returns to a test."""


def dom_id(pattern_id: Mapping[str, object]) -> str:
    """A pattern-matched id as Dash puts it in the page, and names it when it fires (`<it>.<prop>`): its JSON, keys sorted."""
    return json.dumps(pattern_id, sort_keys=True, separators=(",", ":"))


_DASH_STUB: typing.Final = """(noUpdate) => {
    window.dlSetProps = [];
    window.dash_clientside = {
        no_update: noUpdate,
        set_props: (id, props) => window.dlSetProps.push([id, props]),
        callback_context: { triggered: [] },
    };
}"""
"""Dash's `window.dash_clientside`, as far as a script reads it: `set_props` records what it was asked to set."""


_SET_TRIGGERED: typing.Final = """
    const context = window.dash_clientside.callback_context;
    context.triggered = fired.map(([prop_id, value]) => ({ prop_id, value }));
    const [first] = fired;
    const id = first?.[0].slice(0, first[0].lastIndexOf("."));
    context.triggered_id = id?.startsWith("{") ? JSON.parse(id) : id;
"""


_FAKE_GRID: typing.Final = """([id, rows, columns, selected, ready]) => {
    window.dlGrids ??= {};
    let loaded;
    const grid = { rows, selected, filterModel: {}, refreshed: [], filtered: 0, editing: null, listeners: {} };
    grid.fire = (event) => (grid.listeners[event] || []).forEach((listener) => listener());
    const whenReady = new Promise((resolve) => { loaded = resolve; });
    grid.ready = () => loaded(grid.api);
    const node = (row) => ({
        data: row,
        rowIndex: grid.rows.indexOf(row),
        setDataValue: (field, value) => { row[field] = value; grid.fire("cellValueChanged"); },
        setSelected: (on) => {
            const at = grid.rows.indexOf(row);
            grid.selected = [...grid.selected.filter((i) => i !== at), ...(on ? [at] : [])];
        },
    });
    grid.api = {
        getFilterModel: () => grid.filterModel,
        setFilterModel: (model) => { grid.filterModel = model; },
        setGridOption: (_option, value) => { grid.rows = value; },
        refreshCells: ({ rowNodes }) => grid.refreshed.push(rowNodes ? rowNodes.map((n) => n.data.run_id) : "all"),
        getRowNode: (rowId) => {
            const row = grid.rows.find((r) => String(r.run_id) === rowId);
            return row && node(row);
        },
        getColumn: (field) => (columns.includes(field) ? { field } : null),
        onFilterChanged: () => { grid.filtered += 1; },
        getSelectedRows: () => grid.selected.map((i) => grid.rows[i]),
        getSelectedNodes: () => grid.selected.map((i) => node(grid.rows[i])),
        deselectAll: () => { grid.selected = []; },
        isDestroyed: () => false,
        forEachNode: (visit) => grid.rows.forEach((row) => visit(node(row))),
        forEachNodeAfterFilter: (visit) => grid.rows.forEach((row) => visit(node(row))),
        addEventListener: (event, listener) => { (grid.listeners[event] ??= []).push(listener); },
        removeEventListener: (event, listener) => {
            grid.listeners[event] = (grid.listeners[event] || []).filter((l) => l !== listener);
        },
        applyTransaction: ({ add }) => {
            grid.rows.push(...add);
            return { add: add.map(node) };
        },
        startEditingCell: (cell) => { grid.editing = cell; },
    };
    window.dlGrids[id] = grid;
    if (ready) grid.ready();
    window.dash_ag_grid = {
        getApi: (gridId) => (window.dlGrids[gridId]?.loaded ? window.dlGrids[gridId].api : undefined),
        getApiAsync: (gridId) =>
            window.dlGrids[gridId] ? window.dlGrids[gridId].whenReady : Promise.reject(new Error(`no grid ${gridId}`)),
    };
    grid.whenReady = whenReady.then((api) => { grid.loaded = true; return api; });
}"""


class _Builds(BaseModel, frozen=True):
    dev: list[str]


class _Dependency(BaseModel, frozen=True):
    relative_package_path: _Builds


_DASH_DEPENDENCIES: typing.Final = TypeAdapter(list[_Dependency]).validate_python(
    _dash_renderer._js_dist_dependencies  # noqa: SLF001 -- the React Dash serves, which it says nowhere else
)


@dataclass(frozen=True)
class ScriptPage:
    """
    A blank page to call a browser-side script in, without a server or an app: a unit test of a `.js` file.

    It is on an origin of its own, so a script can read and rewrite its address (`history`), and Dash's
    `window.dash_clientside` is there as far as a script reads it (`no_update`, `set_props`, `callback_context`), as
    `url.js` and `dom.js` are (they are on every page of the app). A test is a few calls into the page, so a Hypothesis
    property can try many examples in the time one app-driven browser test takes.
    """

    page: Page

    def reload(self) -> None:
        """A blank page again, with nothing but what every page of the app has: one per example of a property."""
        self.page.goto(f"{SCRIPT_ORIGIN}/")
        self.page.evaluate(_DASH_STUB, NO_UPDATE)
        self.load(URL_JS, DOM_JS)
        self.page.evaluate(
            "window.dlPushes = [];"
            "addEventListener('_dashprivate_pushstate', () => window.dlPushes.push(location.pathname + location.search))"
        )

    def visit(self, search: str) -> None:
        """Put the page at `search` (`?a=1`, or `""` for none), as a link to it would, without loading anything."""
        self.page.evaluate("(search) => history.replaceState(null, '', `/${search}`)", search)

    def load(self, *scripts: Path) -> None:
        """Run `scripts` in the page, in order, as the app serves them (one that puts what others use on `window`)."""
        for script in scripts:
            self.page.add_script_tag(path=script)

    def load_react(self) -> None:
        """Load the React and ReactDOM the app is served (their development builds, which say what went wrong)."""
        for dependency in _DASH_DEPENDENCIES:
            for path in dependency.relative_package_path.dev:
                self.page.add_script_tag(path=Path(dash.__file__).parent / path)

    def call(self, body: str, *args: object, triggered: Mapping[str, object] | None = None) -> object:
        """
        Call `body` as Dash calls a clientside callback's -- as a function expression -- with `args`.

        The body the app registers: a `ClientsideScript`'s `source`, or what its `bind` returns. `triggered` is what
        fired it, each prop (`"<id>.<prop>"`, a pattern-matched id as its JSON) with its value, as
        `callback_context.triggered` says; `triggered_id` is the first one's id, parsed if it is pattern-matched.
        """
        return self.page.evaluate(
            f"([args, fired]) => {{ {_SET_TRIGGERED} return ({body})(...args); }}",
            [list(args), list((triggered or {}).items())],
        )

    def grid(
        self,
        grid_id: str,
        rows: Sequence[Mapping[str, object]],
        *,
        columns: Sequence[str] = (),
        selected: Sequence[int] = (),
        ready: bool = True,
    ) -> None:
        """
        Put a grid of `rows` on the page, as far as a script reads it through dash-ag-grid (`window.dash_ag_grid`).

        A row is found by its `run_id`, as a run list's grid finds its rows; `columns` are the fields that have a column,
        and `selected` the rows (by position) that are. A grid that is not `ready` is still loading: `getApi` has none,
        and `getApiAsync` waits for `ready_grid`. One never put on the page is gone, and `getApiAsync` refuses it.
        """
        self.page.evaluate(_FAKE_GRID, [grid_id, list(rows), list(columns), list(selected), ready])

    def ready_grid(self, grid_id: str) -> None:
        """Finish loading grid `grid_id`, as dash-ag-grid does once its code is in."""
        self.page.evaluate("(id) => window.dlGrids[id].ready()", grid_id)

    def grid_state(self, grid_id: str) -> dict[str, object]:
        """
        What scripts have done to grid `grid_id`.

        Its `rows`, `selected`, `filterModel`, the rows each `refreshCells` drew (`refreshed`, `"all"` for every row), how
        many times its filters ran (`filtered`) and the cell it is editing.
        """
        return self.page.evaluate(
            "(id) => { const { api, ready, whenReady, loaded, fire, listeners, ...state } = window.dlGrids[id]; return state; }",
            grid_id,
        )

    @property
    def set_props(self) -> list[tuple[str | dict[str, object], dict[str, object]]]:
        """What the page asked Dash to set (`dash_clientside.set_props`), in order: each an id (a pattern-matched one parsed), and its props."""
        return [(id_, props) for id_, props in self.page.evaluate("window.dlSetProps")]

    @property
    def query(self) -> dict[str, str]:
        """The page's query parameters, as a page's `layout()` reads them."""
        search: str = self.page.evaluate("location.search")
        return dict(parse_qsl(search.removeprefix("?"), keep_blank_values=True))

    @property
    def pushes(self) -> list[str]:
        """Each address Dash's router was told the page went to (`_dashprivate_pushstate`), in order."""
        return self.page.evaluate("window.dlPushes")

    def serve(self, folder: str, files: Mapping[str, object]) -> list[str]:
        """
        Answer a fetch of `<SCRIPT_ORIGIN>/<folder>/<name>` with `files[name]`: text as text, anything else as JSON.

        A name `files` has no value for is not found. Returns the names the page asks for, in order, as it asks.
        """
        asked: list[str] = []

        def answer(route: Route) -> None:
            name = route.request.url.rsplit("/", 1)[-1]
            asked.append(name)
            match files.get(name):
                case None:
                    route.fulfill(status=404)
                case str() as text:
                    route.fulfill(body=text)
                case body:
                    route.fulfill(json=body)

        self.page.route(f"{SCRIPT_ORIGIN}/{folder}/*", answer)
        return asked


SCRIPT_ORIGIN: typing.Final = "http://dlboard.test"
"""The origin a `ScriptPage` is on, which nothing but the test answers."""


@pytest.fixture
def script_page(page: Page) -> ScriptPage:
    """A `ScriptPage`, on `page` (so a test using it is marked `browser`, see `pytest_collection_modifyitems`)."""
    page.route(
        f"{SCRIPT_ORIGIN}/**", lambda route: route.fulfill(content_type="text/html", body="<!DOCTYPE html>")
    )
    script_page = ScriptPage(page)
    script_page.reload()
    return script_page


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FlaskClient]:
    """A client of an app of the test's own, on sqlite, with no sign-in and no charts."""
    monkeypatch.setenv("DLBOARD_SQLITE_LOCATION", str(tmp_path / "db.sqlite"))
    monkeypatch.setenv("DLBOARD_ARTIFACT_STORE_LOCATION", str(tmp_path / "artifacts"))
    app = build_app([sqlite, filesystem, *LOCAL_AUTH, *BUILTIN_BACKEND])
    yield app.server.test_client()
    dispose_stores(app)


def component_nodes(node: Any) -> list[dict[str, Any]]:  # noqa: ANN401
    """Every component in a serialized Dash tree, depth first."""
    match node:
        case {"props": props}:
            return [
                cast("dict[str, Any]", node),
                *component_nodes(props.get("children")),  # pyrefly: ignore [unknown-argument-type]
            ]
        case list():
            return [found for child in cast("list[Any]", node) for found in component_nodes(child)]
        case _:
            return []


def log_a_run(store: SQLStoreBase[Any], experiment_id: models.ExperimentId) -> models.Run:
    """A run that logged a loss, an accuracy and a learning rate."""
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    logged_at = pendulum.datetime(2026, 1, 1, tz="UTC")
    store.log_metrics(logged_steps(run, {"loss": 0.5, "acc": 0.9}, at=logged_at))
    store.log_hyperparams(models.NewHyperParams.from_raw(run.id, experiment_id, {"lr": 0.1}))
    return run
