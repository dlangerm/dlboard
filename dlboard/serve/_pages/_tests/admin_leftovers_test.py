"""The admin page's Leftovers tab (`_admin_leftovers`): a name is left over when no installed plugin uses it, and only then deleted."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from dash import Dash

from dlboard import models
from dlboard._compat import StrEnum
from dlboard.serve import SettingRule, register_setting
from dlboard.serve._custodian import (
    NewWorkItem,
    Task,
    WorkRule,
    register_run_end_work,
    register_task,
    register_work_kind,
)
from dlboard.serve._pages._admin_leftovers import Leftover, LeftoverKind, drop_leftover, leftovers

if TYPE_CHECKING:
    from collections.abc import Callable

    from dlboard.plugins.data_stores.sqlite import SQLLiteStore


class _Name(StrEnum):
    USED = "used"
    GONE = "gone"
    OTHER = "other"


def _claimed(app: Dash) -> None:
    register_task(app, Task(name=_Name.OTHER, run_once=lambda _ctx: None, claims=frozenset({_Name.USED})))


_USES: dict[str, tuple[LeftoverKind, Callable[[Dash], None]]] = {
    "work-a-task-claims": (LeftoverKind.WORK, _claimed),
    "work-a-request-queues": (
        LeftoverKind.WORK,
        lambda app: register_work_kind(
            app, WorkRule(kind=_Name.USED, scope=models.Scope.PURGE, task=_Name.OTHER)
        ),
    ),
    "work-queued-on-a-run-s-end": (LeftoverKind.WORK, lambda app: register_run_end_work(app, _Name.USED)),
    "a-setting-with-a-rule": (
        LeftoverKind.SETTING,
        lambda app: register_setting(app, SettingRule(key=_Name.USED)),
    ),
    "a-registered-task": (
        LeftoverKind.TASK,
        lambda app: register_task(app, Task(name=_Name.USED, run_once=lambda _ctx: None)),
    ),
}


def _hold(store: SQLLiteStore, admin: models.User, kind: LeftoverKind, name: str, count: int) -> None:
    """Put `count` rows of `name` in `kind`'s table (a task has one record however many)."""
    match kind:
        case LeftoverKind.WORK:
            store.enqueue_work(NewWorkItem(kind=name, key=str(i)) for i in range(count))
        case LeftoverKind.SETTING:
            for i in range(count):
                project = store.create_project(models.NewProject(name=f"{name}{i}", description="")).id
                store.put_scoped_setting(name, project, None, {"i": i}, admin)
        case LeftoverKind.TASK:
            store.ensure_tasks([name])


@pytest.mark.parametrize(("kind", "use"), _USES.values(), ids=_USES.keys())
def test_what_no_installed_plugin_uses_is_left_over_and_deleted_and_what_one_uses_is_refused(
    store: SQLLiteStore, admin: models.User, kind: LeftoverKind, use: Callable[[Dash], None]
) -> None:
    app = Dash(__name__)
    use(app)
    gone = 1 if kind is LeftoverKind.TASK else 3
    _hold(store, admin, kind, _Name.USED, 2)
    _hold(store, admin, kind, _Name.GONE, gone)

    assert leftovers(app, store, store) == [Leftover(kind, _Name.GONE, gone)]
    with pytest.raises(PermissionError, match="not left over"):
        drop_leftover(app, store, store, kind, _Name.USED)
    assert drop_leftover(app, store, store, kind, _Name.GONE) == gone
    assert leftovers(app, store, store) == []


def test_a_name_is_left_over_only_in_the_table_it_was_found_in(
    store: SQLLiteStore, admin: models.User
) -> None:
    """A setting key spelled as a work kind no task claims is not deleted by that kind's Delete, nor the other way."""
    app = Dash(__name__)
    _hold(store, admin, LeftoverKind.WORK, _Name.GONE, 1)
    with pytest.raises(PermissionError):
        drop_leftover(app, store, store, LeftoverKind.SETTING, _Name.GONE)
    assert leftovers(app, store, store) == [Leftover(LeftoverKind.WORK, _Name.GONE, 1)]
