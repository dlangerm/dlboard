"""
A Postgres metadata store, for a shared (multi-user, multi-worker) deployment.

Every setting is an environment variable (`POSTGRES_<FIELD>`, see `PostgresSettings`). psycopg is
libpq-based, so libpq's own environment (`PGPASSFILE`, `PGSERVICE`, `PGSSLCRL`, ...) and service
files keep working underneath these too, for anything not modeled here.

Each server worker process builds its own connection pool: size `pool_size + max_overflow` so that
`workers * (pool_size + max_overflow)` stays under the server's `max_connections` (or put
PgBouncer in front, and see `prepare_threshold`).
"""

from __future__ import annotations

import functools
import json
import selectors
import time
import weakref
from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal, cast, override

import sqlalchemy as sa
from flask import Response, jsonify
from pydantic import BeforeValidator, NonNegativeFloat, NonNegativeInt, PositiveFloat, PositiveInt, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import event
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DisconnectionError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.pool import QueuePool
from structlog.stdlib import get_logger

from dlboard._telemetry import Attributes, attribute
from dlboard.serve import Dependency, SQLStoreBase, set_data_store, wait_for
from dlboard.serve.telemetry import Counter, NoAttributes, ObservedGauge, Unit

if TYPE_CHECKING:
    from collections.abc import Callable

    from dash import Dash
    from sqlalchemy.engine.interfaces import DBAPIConnection
    from sqlalchemy.pool import ConnectionPoolEntry, PoolProxiedConnection

    from dlboard.serve.telemetry import Level

_log = get_logger(__name__)


_SCHEMA_LOCK_KEY: Final = int.from_bytes(b"dlboard")
"""The `pg_advisory_xact_lock` key every dlboard process takes while creating/migrating its schema."""


type SslMode = Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"]
"""libpq's `sslmode`: how hard to insist on (and verify) TLS."""

type TargetSessionAttrs = Literal["any", "read-write", "read-only", "primary", "standby", "prefer-standby"]
"""libpq's `target_session_attrs`: which server of a multi-host `host` list to settle on."""

type SynchronousCommit = Literal["on", "remote_apply", "remote_write", "local", "off"]
"""Postgres's `synchronous_commit`: what a commit waits for before it is reported done."""


def _null_if_empty(value: str | int | None) -> str | int | None:
    """`None` for an environment variable of `null` or nothing at all; anything else as it was."""
    return None if isinstance(value, str) and value.strip().lower() in {"", "null"} else value


class PostgresSettings(BaseSettings):
    """Connection, TLS, timeout, and pool settings, read from `DLBOARD_POSTGRES_*` environment variables."""

    model_config = SettingsConfigDict(env_prefix="DLBOARD_POSTGRES_")

    host: str = "localhost"
    """A host name, IP, or unix-socket directory -- or a comma-separated list of them, for failover."""
    port: PositiveInt = 5432
    database: str = "dlboard"
    user: str = "dlboard"
    password: SecretStr | None = None
    """Left unset, libpq falls back to `PGPASSFILE`/`~/.pgpass` (or passwordless auth)."""
    db_schema: str = "public"
    """The schema dlboard's tables live in -- created if missing -- e.g. to share one database."""
    application_name: str = "dlboard"

    sslmode: SslMode = "prefer"
    sslrootcert: Path | None = None
    sslcert: Path | None = None
    sslkey: Path | None = None
    target_session_attrs: TargetSessionAttrs | None = None
    """E.g. `read-write` with a multi-host `host`, to always land on the current primary."""

    connect_timeout_s: PositiveInt = 10
    statement_timeout_ms: NonNegativeInt | None = None
    """Server-side cap on any one statement; unset leaves the server's own default (usually none)."""
    idle_in_transaction_session_timeout_ms: NonNegativeInt | None = None
    synchronous_commit: SynchronousCommit | None = None
    """
    Whether a commit waits for the disk, for dlboard's sessions; unset leaves the server's own (`on` by default).

    `off` lets a crash of Postgres or its machine lose the last moments of commits it already reported (three times
    `wal_writer_delay`, 0.6 s by default), never corrupting anything: for a database on spinning disks, see
    docs/disks.md.
    """
    keepalives_idle_s: PositiveInt | None = None
    """Seconds of idleness before TCP keepalives start -- for load balancers that drop idle connections."""

    pool_size: PositiveInt = 5
    max_overflow: NonNegativeInt = 10
    pool_timeout_s: PositiveFloat = 30
    pool_recycle_s: PositiveInt = 1800
    """Replace a pooled connection older than this, ahead of any proxy/server idle cutoff."""
    pool_pre_ping: bool = True
    """Check a pooled connection is alive before handing it out (survives failovers and restarts): see `_Liveness`."""
    pool_pre_ping_idle_s: NonNegativeFloat = 30
    """
    Ping only a pooled connection idle longer than this; one used since is only checked for the server having closed it,
    which takes no round trip. `0` pings every one, a round trip on every store call.
    """
    prepare_threshold: Annotated[NonNegativeInt | None, BeforeValidator(_null_if_empty)] = 5
    """
    psycopg's server-side prepared statements; set to `null` behind PgBouncer's transaction pooling.

    An empty value is `null` too: it is what a Kubernetes manifest's `value: null` sets the variable to.
    """

    connect_args: dict[str, str] = {}
    """Any other libpq connection parameter (as a JSON object), e.g. `{"sslcrl": "/etc/ssl/crl.pem"}`."""

    def libpq_connect_args(self) -> dict[str, Any]:
        """Everything psycopg's `connect()` gets: libpq parameters, plus psycopg's own `prepare_threshold`."""
        # Every session in UTC, so timestamps read back with a UTC offset whatever the server's own TimeZone is.
        options = {
            "TimeZone": "UTC",
            "statement_timeout": self.statement_timeout_ms,
            "idle_in_transaction_session_timeout": self.idle_in_transaction_session_timeout_ms,
            "synchronous_commit": self.synchronous_commit,
        }
        libpq = {
            "host": self.host,
            "port": self.port,
            "dbname": self.database,
            "user": self.user,
            "password": self.password.get_secret_value() if self.password is not None else None,
            "application_name": self.application_name,
            "sslmode": self.sslmode,
            "sslrootcert": self.sslrootcert,
            "sslcert": self.sslcert,
            "sslkey": self.sslkey,
            "target_session_attrs": self.target_session_attrs,
            "connect_timeout": self.connect_timeout_s,
            "keepalives_idle": self.keepalives_idle_s,
            "options": " ".join(f"-c {name}={value}" for name, value in options.items() if value is not None),
        }
        return {
            **{name: str(value) for name, value in libpq.items() if value is not None},
            "prepare_threshold": self.prepare_threshold,
            **self.connect_args,
        }


_STILL_STARTING: Final = (
    "the database system is starting up",
    "the database system is not yet accepting connections",
    "the database system is in recovery mode",
    "the database system is shutting down",
)
"""What a server that is reachable but not ready says in its `FATAL:` reply (SQLSTATE `57P03`, `cannot_connect_now`)."""


def _unreachable(exc: Exception) -> bool:
    """
    Whether `exc` means the server can't be reached *yet*, which waiting can fix.

    psycopg gives a failed connection no SQLSTATE, whatever the reason, so the only way to tell is libpq's message. A
    connection that never got an answer (no DNS entry, refused, closed mid-handshake) has no `FATAL:` in it, and
    neither has an answer that says the server is still starting. Any other `FATAL:` is a real answer (a wrong
    password, a database that doesn't exist), and retrying it only delays the error.
    """
    match exc:
        case OperationalError(orig=BaseException() as orig):
            message = str(orig)
            return "FATAL:" not in message or any(starting in message for starting in _STILL_STARTING)
        case _:
            return False


def _bind_for_copy(column_type: sa.types.TypeEngine[Any], dialect: sa.Dialect) -> Callable[[Any], Any] | None:
    """
    How a value of `column_type` is written as the text COPY takes, as an INSERT would write it.

    A JSON column's value is serialized by the driver for an INSERT, so COPY has to serialize it itself. Anything else
    goes through the column type's own bind processing, which is what an INSERT applies too.
    """
    impl = column_type.dialect_impl(dialect)
    inner = impl.impl_instance if isinstance(impl, sa.TypeDecorator) else impl
    if isinstance(inner, sa.JSON):
        return lambda value: None if value is None else json.dumps(value)
    return column_type.bind_processor(dialect)


class _PoolState(StrEnum):
    IN_USE = "in_use"
    """Checked out by a request or a task: past `pool_size`, the rest are overflow, closed again once given back."""
    IDLE = "idle"
    """Open, in the pool, waiting for the next to need one."""


class _PoolLabel(StrEnum):
    STATE = "dlboard.db.pool.state"


@dataclass(frozen=True, slots=True)
class _PoolAttributes(Attributes):
    state: _PoolState = attribute(_PoolLabel.STATE)


_CONNECTIONS = ObservedGauge[_PoolAttributes](
    "dlboard.db.pool.connections",
    Unit.CONNECTIONS,
    "Each process's pooled Postgres connections, in use and idle.",
)
_POOL_TIMEOUTS = Counter[NoAttributes](
    "dlboard.db.pool.timeouts",
    Unit.REQUESTS,
    "Requests turned away with a 503 for waiting DLBOARD_POSTGRES_POOL_TIMEOUT_S for a database connection.",
)


def _pool_levels(engine: weakref.ref[sa.Engine]) -> list[Level[_PoolAttributes]]:
    """How many of `engine`'s pooled connections are in use and idle now; none once it is gone."""
    match engine():
        case sa.Engine(pool=QueuePool() as pool):
            return [
                (pool.checkedout(), _PoolAttributes(state=_PoolState.IN_USE)),
                (pool.checkedin(), _PoolAttributes(state=_PoolState.IDLE)),
            ]
        case _:
            return []


def _pool_exhausted(exhausted: PoolTimeoutError) -> tuple[Response, int, dict[str, str]]:
    """
    A request that waited out `pool_timeout_s` for a connection: a 503 to try again soon, not a 500, and counted.

    Every connection this worker may open was busy that long: the pool is too small for the load (see the module).
    """
    _POOL_TIMEOUTS.add(1)
    _log.warning("A request waited too long for a database connection", error=str(exhausted))
    return (
        jsonify(error="The database is busy: try again shortly"),
        HTTPStatus.SERVICE_UNAVAILABLE,
        {"Retry-After": "5"},
    )


_RETURNED_AT: Final = "dlboard_returned_at"
"""Where a pooled connection's record keeps when it was last given back (`time.monotonic`), for `_Liveness`."""


@dataclass(frozen=True)
class _Liveness:
    """
    SQLAlchemy's `pool_pre_ping`, without its round trip on every checkout (#865).

    What a ping finds is a connection the server or a proxy has closed (a restart, `pg_terminate_backend`, an idle
    cutoff), and that is already on the socket, as the server's goodbye or the close itself: a zero-timeout poll sees it.
    A connection dropped without a word (a host gone, a NAT entry expired) hangs a ping as long as it would a query, so a
    ping on every checkout never saved those; they come of sitting idle, so one idle longer than `idle_s` is still pinged.
    A connection found dead is replaced before anything is sent on it (`DisconnectionError`, which the pool retries).
    """

    dialect: sa.Dialect
    idle_s: float

    def watch(self, engine: sa.Engine) -> None:
        event.listen(engine, "checkin", self._given_back)
        event.listen(engine, "checkout", self._checked_out)

    @staticmethod
    def _given_back(_dbapi_connection: DBAPIConnection | None, record: ConnectionPoolEntry) -> None:
        record.info[_RETURNED_AT] = time.monotonic()

    def _checked_out(
        self, dbapi_connection: DBAPIConnection, record: ConnectionPoolEntry, _proxy: PoolProxiedConnection
    ) -> None:
        returned_at: float | None = record.info.pop(_RETURNED_AT, None)
        if returned_at is None:
            return  # connected just now
        if self._closed_by_server(dbapi_connection) or (
            time.monotonic() - returned_at > self.idle_s and not self._answers(dbapi_connection)
        ):
            raise DisconnectionError

    def _answers(self, dbapi_connection: DBAPIConnection) -> bool:
        try:
            return self.dialect.do_ping(dbapi_connection)
        except self._driver_errors():
            return False

    def _closed_by_server(self, dbapi_connection: DBAPIConnection) -> bool:
        """Whether a connection nothing is waiting on has anything to read: only a server or proxy closing it sends any."""
        try:
            fd: int = cast("Any", dbapi_connection).pgconn.socket
        except self._driver_errors():
            return True  # libpq already knows it is closed
        with selectors.DefaultSelector() as selector:
            selector.register(fd, selectors.EVENT_READ)
            return bool(selector.select(timeout=0))

    def _driver_errors(self) -> type[Exception]:
        """The driver's `Error` (psycopg's), through the dialect: psycopg is the `postgres` extra, never imported here."""
        errors: type[Exception] = cast("Any", self.dialect).loaded_dbapi.Error
        return errors


class PostgresStore(SQLStoreBase[PostgresSettings]):
    """Use a Postgres database as the data store."""

    def __init__(self, settings: PostgresSettings) -> None:
        """Connect with `settings`, and create/migrate dlboard's schema in it."""
        engine = sa.create_engine(
            # Every connection parameter goes through `connect_args` -- never into the URL, which
            # would put the password in every `repr` of the engine.
            "postgresql+psycopg://",
            hide_parameters=True,  # a failing statement's error text must not carry the values bound into it
            connect_args=settings.libpq_connect_args(),
            pool_size=settings.pool_size,
            max_overflow=settings.max_overflow,
            pool_timeout=settings.pool_timeout_s,
            pool_recycle=settings.pool_recycle_s,
        )
        if settings.pool_pre_ping:
            _Liveness(engine.dialect, settings.pool_pre_ping_idle_s).watch(engine)
        # The database may still be coming up (a host that has just rebooted): see `wait_for`.
        wait_for(Dependency.DATABASE, lambda: engine.connect().close(), transient=_unreachable)
        super().__init__(engine, schema=settings.db_schema)
        # Held weakly: the gauge outlives a store (a test makes many), and must not keep one's pool open.
        _CONNECTIONS.observe(functools.partial(_pool_levels, weakref.ref(engine)))

    @override
    def _insert_ignoring_conflicts(self, table: sa.Table) -> sa.Insert:
        return postgresql.insert(table).on_conflict_do_nothing()

    @override
    def _autocommit(self, conn: sa.Connection) -> bool:
        """Autocommit, psycopg's: a statement alone is sent alone, not after a `BEGIN` and before a `COMMIT` (#865)."""
        conn.execution_options(isolation_level="AUTOCOMMIT")
        return True

    @override
    def _bulk_insert(self, conn: sa.Connection, table: sa.Table, rows: list[dict[str, Any]]) -> None:
        """
        Load the rows with COPY, not an executemany.

        An executemany is a round trip per row, which for a batch of tens of thousands of metric rows was most of an
        ingest. COPY is one statement and a stream of rows. Each value is written as an INSERT would write it.
        """
        columns = list(rows[0])
        dialect = self._engine.dialect
        processors = [_bind_for_copy(table.c[column].type, dialect) for column in columns]
        names = ", ".join(dialect.identifier_preparer.quote(column) for column in columns)
        target = dialect.identifier_preparer.format_table(table)
        # The DBAPI connection is psycopg's: SQLAlchemy types it loosely, and COPY is psycopg's own API.
        raw = cast("Any", conn.connection.dbapi_connection)
        with raw.cursor() as cursor, cursor.copy(f"COPY {target} ({names}) FROM STDIN") as copy:
            for row in rows:
                copy.write_row(
                    [
                        process(row[c]) if process else row[c]
                        for process, c in zip(processors, columns, strict=True)
                    ]
                )

    @override
    def _skip_flush(self, conn: sa.Connection) -> None:
        """
        Commit once the WAL is written, not flushed: on spinning disks a flush is most of an ingest (#858).

        Lost only if Postgres itself crashes before its WAL writer flushes (within `wal_writer_delay` three times over),
        and never left half-applied: the transaction is there whole or not at all.
        """
        conn.exec_driver_sql("SET LOCAL synchronous_commit = off")

    @override
    def _prepare_schema(self, conn: sa.Connection) -> None:
        """
        Serialize schema creation across processes, then make sure the schema itself exists.

        Every worker process starts up against the same database at once, and concurrent
        `CREATE TABLE IF NOT EXISTS` for the same table can fail on Postgres (a unique violation in
        its catalog) rather than wait -- so each takes this transaction-scoped advisory lock first,
        and the rest find the tables already there once they get it.
        """
        conn.execute(sa.select(sa.func.pg_advisory_xact_lock(_SCHEMA_LOCK_KEY)))
        conn.execute(sa.schema.CreateSchema(self._metadata.schema or "public", if_not_exists=True))

    @classmethod
    def get_or_create(cls, settings: PostgresSettings) -> PostgresStore:
        """Create."""
        return cls(settings)


def plug(app: Dash) -> None:
    """Connect the data store, and answer a request that waited out the pool for a connection (`_pool_exhausted`)."""
    set_data_store(app, PostgresStore.get_or_create(PostgresSettings()))
    app.server.register_error_handler(PoolTimeoutError, _pool_exhausted)
