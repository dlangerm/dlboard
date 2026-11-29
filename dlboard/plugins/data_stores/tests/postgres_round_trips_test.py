"""
What a store call waits on over the wire on Postgres, counted from libpq's own trace of the protocol (#865).

A round trip is a message the client then waits on an answer to: a simple `Query`, the `Sync` that ends a statement
of the extended protocol, and the `CopyDone` that ends a `COPY`'s rows.
"""

from __future__ import annotations

from contextlib import ExitStack
from typing import TYPE_CHECKING, Any, TextIO, cast

import pendulum
import psycopg
import pytest
import sqlalchemy as sa
from psycopg.pq import Trace
from sqlalchemy import event

from dlboard import models
from dlboard.plugins.data_stores.postgres import PostgresSettings, PostgresStore
from dlboard.serve._backend import _api_tokens
from dlboard.serve._backend._authorization import AuthorizingDataStore

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from sqlalchemy.engine.interfaces import DBAPIConnection
    from sqlalchemy.pool import ConnectionPoolEntry

pytestmark = pytest.mark.postgres

_WAITS = ("Query", "Sync", "CopyDone")


class _Wire:
    """Every message each connection of a store sends, from libpq's trace of it."""

    def __init__(self, store: PostgresStore, trace: Path, out: TextIO) -> None:
        self._trace = trace
        self._out = out
        store._engine.dispose()  # so every connection from here on is made, and traced, anew
        event.listen(store._engine, "connect", self._traced)

    def _traced(self, dbapi_connection: DBAPIConnection, _record: ConnectionPoolEntry) -> None:
        pgconn = cast("psycopg.Connection[Any]", dbapi_connection).pgconn
        pgconn.trace(self._out.fileno())
        pgconn.set_trace_flags(Trace.SUPPRESS_TIMESTAMPS | Trace.REGRESS_MODE)

    def sent(self, call: Callable[[], object]) -> list[str]:
        """What `call` sent and then waited on, by message (a `Query` by its statement's first word)."""
        self._trace.write_text("")
        call()
        self._out.flush()
        messages = [
            line.split("\t") for line in self._trace.read_text().splitlines() if line.startswith("F\t")
        ]
        return [
            fields[3].strip().strip('"').split(" ")[0].rstrip(";") or ";"
            if fields[2] == "Query"
            else fields[2]
            for fields in messages
            if fields[2].split(" ")[0] in _WAITS
        ]


@pytest.fixture
def wire(tmp_path: Path) -> Iterator[Callable[[PostgresStore], _Wire]]:
    """Traces the connections of each store it is given, until the test ends."""
    stores: list[PostgresStore] = []
    with ExitStack() as files:

        def traced(store: PostgresStore) -> _Wire:
            stores.append(store)
            trace = tmp_path / f"trace-{len(stores)}"
            return _Wire(store, trace, files.enter_context(trace.open("w")))

        yield traced
        for store in stores:
            store._engine.dispose()  # before its trace closes: libpq writes a connection's goodbye to it


@pytest.fixture
def store(postgres_settings: PostgresSettings) -> Iterator[PostgresStore]:
    store = PostgresStore(postgres_settings)
    yield store
    store.dispose()


def _batch_from_a_member(store: PostgresStore) -> tuple[str, models.User, models.Run]:
    """A run in a project its sender is a member of, and the sender's token for it, already used once."""
    store.get_or_create_user(models.Principal.unverified("first"))  # the store's bootstrap admin
    user = store.get_or_create_user(models.Principal.unverified("sender"))
    project = store.create_project(models.NewProject(name="p", description=""))
    store.set_project_grant(
        models.NewProjectGrant(project_id=project.id, user_id=user.id, role=models.ProjectRole.EDITOR)
    )
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id))
    run = store.create_run(models.NewRun(experiment_id=experiment.id))
    _, raw = _api_tokens.mint_api_token(store, user, "ci")
    _api_tokens.user_for_token(store, raw)  # notes the token used, a write it makes at most once a minute
    return raw, user, run


def test_a_batch_waits_on_its_statements_and_its_two_transactions_alone(
    store: PostgresStore, wire: Callable[[PostgresStore], _Wire]
) -> None:
    raw, user, run = _batch_from_a_member(store)
    batch = models.LoggedMetrics(
        metrics={"loss": 0.1},
        step=0,
        experiment_id=run.experiment_id,
        run_id=run.id,
        timestamp_utc=pendulum.now(pendulum.UTC),
    )
    traced = wire(store)
    store.get_run(
        run.id
    )  # a first call connects; checking a connection out again is what every later call does

    gate = traced.sent(lambda: _api_tokens.user_for_token(store, raw))
    check = traced.sent(
        lambda: AuthorizingDataStore(store, user, enforce_grants=True).require_runs_write(
            {(run.id, run.experiment_id)}
        )
    )
    rows = traced.sent(lambda: store.log_metrics([batch]))

    assert gate == ["Sync"]  # the token with its user, no ping, `BEGIN` or `COMMIT`
    assert check == ["Sync", "Sync"]  # where the run lives, then the sender's grants
    assert rows == [
        "BEGIN",
        "COPY",
        "CopyDone",
        "Sync",  # the run's liveness check
        "COMMIT",
        "BEGIN",
        "SET",
        "Sync",  # the experiment's activity
        "Sync",  # the run's last contact
        "COMMIT",
    ]


def test_a_connection_idle_longer_than_the_setting_is_pinged_first(
    postgres_settings: PostgresSettings, wire: Callable[[PostgresStore], _Wire]
) -> None:
    store = PostgresStore(postgres_settings.model_copy(update={"pool_pre_ping_idle_s": 0}))
    try:
        traced = wire(store)
        list(store.get_projects())  # connects: a connection made just now is not pinged

        assert traced.sent(lambda: list(store.get_projects())) == [
            ";",
            "SELECT",
        ]  # no parameters: a simple `Query`
    finally:
        store.dispose()


@pytest.mark.parametrize("idle_s", [0, 3600])
def test_a_pooled_connection_the_server_closed_is_replaced_before_it_is_used(
    postgres_settings: PostgresSettings, idle_s: float
) -> None:
    """Pinged or not: the server's goodbye is already on the socket of a connection it terminated."""
    store = PostgresStore(postgres_settings.model_copy(update={"pool_pre_ping_idle_s": idle_s}))
    try:
        with store._engine.connect() as conn:
            pid: int = conn.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
        with psycopg.connect(**postgres_settings.libpq_connect_args(), autocommit=True) as admin:
            # Asked to stop, not yet gone: as after a restart, the connection is next used once its backend is.
            admin.execute("SELECT pg_terminate_backend(%s, 5000)", [pid])

        assert list(store.get_projects()) == []
    finally:
        store.dispose()
