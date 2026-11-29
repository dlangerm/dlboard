"""What a batch's commits wait for on Postgres: its rows for the disk, the bookkeeping after them not (#858)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NamedTuple, cast

import pendulum
import pytest
import sqlalchemy as sa
from sqlalchemy import event

from dlboard import models
from dlboard.plugins.data_stores.postgres import PostgresSettings, PostgresStore

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


class _Commit(NamedTuple):
    """One committed transaction: what it sent, and the `synchronous_commit` it committed with."""

    statements: list[str]
    synchronous_commit: str


@pytest.fixture
def postgres_store(postgres_settings: PostgresSettings) -> Iterator[PostgresStore]:
    store = PostgresStore(postgres_settings)
    yield store
    store.dispose()


def _metrics(store: PostgresStore, run: models.Run) -> None:
    store.log_metrics(
        [
            models.LoggedMetrics(
                metrics={"loss": 0.1},
                step=0,
                experiment_id=run.experiment_id,
                run_id=run.id,
                timestamp_utc=pendulum.now(pendulum.UTC),
            )
        ]
    )


def _artifacts(store: PostgresStore, run: models.Run) -> None:
    store.log_artifact_refs(
        [
            models.Artifact(
                key="img",
                fname="i.png",
                run_id=run.id,
                experiment_id=run.experiment_id,
                step=0,
                ref="ref://a",
            )
        ]
    )


@pytest.mark.postgres
@pytest.mark.parametrize("log", [_metrics, _artifacts])
def test_a_batch_waits_for_the_disk_but_its_bookkeeping_does_not(
    postgres_store: PostgresStore, log: Callable[[PostgresStore, models.Run], None]
) -> None:
    project = postgres_store.create_project(models.NewProject(name="p", description=""))
    experiment = postgres_store.create_experiment(models.NewExperiment(project_id=project.id))
    run = postgres_store.create_run(models.NewRun(experiment_id=experiment.id))
    engine = postgres_store._engine
    commits: list[_Commit] = []
    sent: list[str] = []

    def record(_conn: sa.Connection, _cursor: object, sql: str, *_: object) -> None:
        sent.append(sql)

    def commit(conn: sa.Connection) -> None:
        # Asked of the driver's own connection: SQLAlchemy's would run inside the very commit being recorded.
        raw = cast("Any", conn.connection.dbapi_connection)
        setting: str = raw.execute("SHOW synchronous_commit").fetchone()[0]
        commits.append(_Commit(sent.copy(), setting))
        sent.clear()

    event.listen(engine, "before_cursor_execute", record)
    event.listen(engine, "commit", commit)
    try:
        # Twice: the second batch's rows commit on a connection the first's bookkeeping gave back to the pool.
        log(postgres_store, run)
        log(postgres_store, run)
    finally:
        event.remove(engine, "before_cursor_execute", record)
        event.remove(engine, "commit", commit)

    rows = [c for c in commits if any("FOR SHARE" in s for s in c.statements)]
    bookkeeping = [
        c for c in commits if any(s.startswith("UPDATE") and '"Experiment" SET' in s for s in c.statements)
    ]
    assert [c.synchronous_commit for c in rows] == ["on", "on"]
    assert [c.synchronous_commit for c in bookkeeping] == ["off", "off"]
    # The run is noted in the same transaction as the experiment's counter, not one of its own.
    assert all(any(s.startswith("UPDATE") and '"Run" SET' in s for s in c.statements) for c in bookkeeping)
    assert len(commits) == len(rows) + len(bookkeeping)
