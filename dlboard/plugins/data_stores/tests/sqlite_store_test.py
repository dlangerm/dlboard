"""Tests for `SQLLiteStore`'s connection setup: WAL mode, busy-timeout retry, and schema-prep locking."""

from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import pendulum
import pytest
import sqlalchemy as sa

from dlboard import models
from dlboard.plugins.data_stores.sqlite import DEFAULT_BUSY_TIMEOUT_MS, AppSettings, SQLLiteStore
from dlboard.serve import SCHEMA_PREP_OPTION

if TYPE_CHECKING:
    from pathlib import Path


def test_connect_enables_wal_journal_mode(store: SQLLiteStore) -> None:
    ((mode,),) = store._execute(sa.text("PRAGMA journal_mode"))
    assert mode.lower() == "wal"


def test_get_or_create_defaults_busy_timeout(tmp_path: Path) -> None:
    created = SQLLiteStore.get_or_create(tmp_path / "default.sqlite")
    assert created._busy_timeout_ms == DEFAULT_BUSY_TIMEOUT_MS


def test_get_or_create_honors_a_custom_busy_timeout(tmp_path: Path) -> None:
    created = SQLLiteStore.get_or_create(tmp_path / "custom.sqlite", busy_timeout_ms=500)
    assert created._busy_timeout_ms == 500


@pytest.mark.parametrize(("setting", "pragma"), [(None, 2), ("FULL", 2), ("NORMAL", 1)])
def test_every_connection_commits_as_durably_as_the_setting_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: str | None, pragma: int
) -> None:
    """Unset is SQLite's own `FULL` (2): a commit waits for the disk. `NORMAL` (1) waits only at checkpoints (#859)."""
    if setting is not None:
        monkeypatch.setenv("DLBOARD_SQLITE_SYNCHRONOUS", setting)
    created = SQLLiteStore.get_or_create(tmp_path / "db.sqlite", synchronous=AppSettings().sqlite_synchronous)

    ((synchronous,),) = created._execute(sa.text("PRAGMA synchronous"))
    assert synchronous == pragma


def test_concurrent_first_time_schema_creation_does_not_race(tmp_path: Path) -> None:
    """
    Regression test for the race this module's `_begin` closes.

    Several processes starting against the same brand-new database at once can each see "no
    schema yet" and race to create one. Constructing several stores against the same path at once
    must not raise, and every one of them must end up with a working, migrated schema.
    """
    location = tmp_path / "concurrent.sqlite"
    with ThreadPoolExecutor(max_workers=5) as pool:
        stores = [
            future.result(timeout=10) for future in [pool.submit(SQLLiteStore, location) for _ in range(5)]
        ]

    for created in stores:
        assert [tuple(row) for row in created._execute(sa.select(1))] == [(1,)]
        created.dispose()


def test_writer_holding_the_database_does_not_lock_out_a_concurrent_reader(store: SQLLiteStore) -> None:
    """
    WAL mode's whole point: a reader must not block on -- or be blocked by -- an in-progress writer.

    Without WAL (the sqlite3 default), the writer thread's open transaction below would make the
    main thread's read either block for the full busy-timeout or raise `OperationalError: database
    is locked`, depending on timing. Regression coverage for that: this must return promptly instead.
    """
    writer_holds_lock = threading.Event()
    release_writer = threading.Event()

    def hold_write_lock() -> None:
        with sqlite3.connect(store._location, timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000) as conn:
            conn.execute("BEGIN IMMEDIATE")
            writer_holds_lock.set()
            release_writer.wait(timeout=5)

    writer = threading.Thread(target=hold_write_lock)
    writer.start()
    try:
        assert writer_holds_lock.wait(timeout=5)
        assert [tuple(row) for row in store._execute(sa.select(1))] == [(1,)]
    finally:
        release_writer.set()
        writer.join(timeout=5)


def test_adding_runs_to_a_comparison_waits_out_a_writer_rather_than_fail(store: SQLLiteStore) -> None:
    """
    Regression: `add_comparison_runs` read before it wrote, so a write that committed meanwhile (a training run's metrics,
    say) made SQLite refuse its insert at once ("database is locked"), however long the busy timeout.
    """
    project = store.create_project(models.NewProject(name="p", description=""))
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id))
    first, second = (store.create_run(models.NewRun(experiment_id=experiment.id)).id for _ in range(2))
    owner = store.get_or_create_user(models.Principal.unverified("owner"))
    page = store.create_comparison(
        models.Page[Any, Any],
        models.NewPage[Any, Any](project_id=project.id, owner_id=owner.id, name="c"),
        frozenset({first}),
    )
    writing, release = threading.Event(), threading.Event()

    def commit_a_write_meanwhile() -> None:
        with sqlite3.connect(store._location, timeout=5) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute('UPDATE "Run" SET name = ? WHERE id = ?', ("renamed", first))
            writing.set()
            release.wait(timeout=5)

    writer = threading.Thread(target=commit_a_write_meanwhile)
    writer.start()
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert writing.wait(timeout=5)
        added = pool.submit(store.add_comparison_runs, page.id, frozenset({second}), added_by=owner.id)
        time.sleep(0.3)  # long enough for a read to have taken its snapshot, under the writer's lock
        release.set()
        assert added.result(timeout=10) == 1
    writer.join(timeout=5)


def test_foreign_keys_are_off_only_during_schema_prep(store: SQLLiteStore) -> None:
    """
    `_begin` turns enforcement off for the one schema-prep transaction, not for ordinary ones.

    A batch migration's table-recreate needs it off (see `_begin`'s docstring) -- but every ordinary
    connection must still enforce it, or a bug elsewhere could silently orphan a row.
    """
    ((ordinary,),) = store._execute(sa.text("PRAGMA foreign_keys"))
    assert ordinary == 1

    with store._engine.connect() as conn:
        conn = conn.execution_options(**{SCHEMA_PREP_OPTION: True})
        with conn.begin():
            ((during_schema_prep,),) = conn.execute(sa.text("PRAGMA foreign_keys")).fetchall()
    assert during_schema_prep == 0


def test_verify_schema_raises_on_a_dangling_foreign_key(store: SQLLiteStore) -> None:
    """
    `_verify_schema` is the safety net `_begin` turning enforcement off during migrations needs.

    Simulates what a buggy batch table-recreate could otherwise leave behind: an `Experiment` row
    whose `project_id` points nowhere. Enforcement has to be off to even construct that row.
    """
    with store._engine.connect() as conn:
        conn = conn.execution_options(**{SCHEMA_PREP_OPTION: True})
        with conn.begin():
            conn.execute(
                sa.insert(store.tables[models.Experiment]).values(
                    id=1,
                    project_id=999,
                    name="",
                    description="",
                    revision=0,
                    notes_revision=0,
                    created_at=pendulum.now(pendulum.UTC),
                )
            )
            with pytest.raises(RuntimeError, match="dangling foreign-key"):
                store._verify_schema(conn)
