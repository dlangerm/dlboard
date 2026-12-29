"""The admin page: a trash can (restore/purge soft-deleted entities) and an audit log viewer."""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, cast

import dash_mantine_components as dmc
import pendulum
from dash import ALL, Dash, Input, Output, State, html, no_update
from dash.dcc import Store
from dash.exceptions import PreventUpdate
from structlog.stdlib import get_logger

from dlboard import models, serve
from dlboard._version import __version__
from dlboard.serve import _constants as constants
from dlboard.serve._backend._app_slot import current_dash_app
from dlboard.serve._backend._purge_work import PurgeWork, entity_purge, entity_purge_key
from dlboard.serve._component_ids import ButtonId, DivId, ModalId, StoreId, ValueId
from dlboard.serve._custodian import TaskStore, get_task_store, registered_tasks
from dlboard.serve._pages import _dash_helpers
from dlboard.serve._pages._admin_leftovers import LEFTOVERS_TAB, leftovers_panel, register_leftovers_tab
from dlboard.serve._pages._admin_tasks import render_background_tasks
from dlboard.serve._url import relative_path

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from dash.development.base_component import Component

    from dlboard.models import AuditLogEntry, DataStore, InstalledPlugin, User

_log = get_logger(__name__)


class _AdminPage:
    """Page tag: marks a component id as belonging to `simple_admin_page.py`."""


# Route-skeleton container: declared here (the owning plugin), imported by serve/_pages/admin.py.
PAGE_ADMIN_ID: DivId[_AdminPage] = DivId("admin-container")

ADMIN_TABS_ID: ValueId[_AdminPage] = ValueId("admin-tabs")
ADMIN_TRASH_CONTENT_ID: DivId[_AdminPage] = DivId("admin-trash-content")
ADMIN_AUDIT_LOG_CONTENT_ID: DivId[_AdminPage] = DivId("admin-audit-log-content")
ADMIN_ABOUT_CONTENT_ID: DivId[_AdminPage] = DivId("admin-about-content")
ADMIN_USERS_CONTENT_ID: DivId[_AdminPage] = DivId("admin-users-content")
ADMIN_TASKS_CONTENT_ID: DivId[_AdminPage] = DivId("admin-tasks-content")
ADMIN_NOTIFY_ID: DivId[_AdminPage] = DivId("admin-notify")
"""Where the admin page says why something it was asked to do was not done: it reloads only once it was."""
ADMIN_INITIAL_TAB_ID: StoreId[_AdminPage] = StoreId("admin-initial-tab")
# Pattern-matched "type" discriminators, not standalone component ids -- plain strings.
ADMIN_RESTORE_BUTTON_TYPE: Final = "admin-restore-button"
ADMIN_PURGE_BUTTON_TYPE: Final = "admin-purge-button"
ADMIN_USER_ACTION_TYPE: Final = "admin-user-action"
ADMIN_PURGE_MODAL_ID: ModalId[_AdminPage] = ModalId("admin-purge-modal")
ADMIN_PURGE_CONFIRM_ID: ButtonId[_AdminPage] = ButtonId("admin-purge-confirm")
ADMIN_PURGE_CANCEL_ID: ButtonId[_AdminPage] = ButtonId("admin-purge-cancel")
ADMIN_PENDING_PURGE_STORE_ID: StoreId[_AdminPage] = StoreId("admin-pending-purge-store")

# One (label, entity type, lister, restorer) tuple per soft-deletable entity -- the single place
# that needs to grow if a new soft-deletable entity is ever added.
_TRASH_KINDS: tuple[tuple[str, models.EntityType], ...] = (
    ("Project", models.EntityType.PROJECT),
    ("Experiment", models.EntityType.EXPERIMENT),
    ("Run", models.EntityType.RUN),
    ("Artifact", models.EntityType.ARTIFACT),
)


type _Trashed = models.Project | models.Experiment | models.Run | models.Artifact


def _list_deleted(store: DataStore[...], entity_type: models.EntityType, limit: int) -> Iterable[_Trashed]:
    match entity_type:
        case models.EntityType.PROJECT:
            return store.list_deleted_projects(limit=limit)
        case models.EntityType.EXPERIMENT:
            return store.list_deleted_experiments(limit=limit)
        case models.EntityType.RUN:
            return store.list_deleted_runs(limit=limit)
        case models.EntityType.ARTIFACT:
            return store.list_deleted_artifacts(limit=limit)


def _restore(store: DataStore[...], entity_type: models.EntityType, entity_id: int, actor: User) -> None:
    match entity_type:
        case models.EntityType.PROJECT:
            store.restore_project(models.ProjectId(entity_id), actor)
        case models.EntityType.EXPERIMENT:
            store.restore_experiment(models.ExperimentId(entity_id), actor)
        case models.EntityType.RUN:
            store.restore_run(models.RunId(entity_id), actor)
        case models.EntityType.ARTIFACT:
            store.restore_artifact(entity_id, actor)


def _purge_key(entity_type: models.EntityType, item: _Trashed) -> str | None:
    """The key `item`'s purge is queued under; `None` for an artifact not stored yet, which the Trash never lists."""
    return None if item.id is None else entity_purge_key(entity_type, item.id)


@dataclass(frozen=True)
class _Purging:
    """A row's purge, queued: under way, or failing since its last try (`error`), tried again later as it backs off."""

    error: str | None


def _purge_of(key: str | None, queued: Mapping[str, str | None]) -> _Purging | None:
    """The purge queued under `key`, if one is (`TaskStore.queued_work`), with why it last failed."""
    return _Purging(queued[key]) if key is not None and key in queued else None


def _trash_actions(entity_type: models.EntityType, item: _Trashed, purge: _Purging | None) -> Component:
    """
    A Trash row's Restore and Purge; or, once its purge is queued, that it is under way, or failing and why.

    A purge under way is the custodian's to finish, a batch at a time: restoring halfway would bring back part of it, so
    neither is offered. One that keeps failing (its requester gone, say) is tried again for good, so Restore comes back
    beside why: a restored entity's purge finds nothing to purge and ends. Asking for a purge again queues nothing more.
    """

    def button(label: str, kind: str, color: str) -> Component:
        return dmc.Button(
            label,
            id={"type": kind, "entity_type": entity_type.value, "id": item.id},
            size="xs",
            color=color,
            variant="light",
        )

    restore = button("Restore", ADMIN_RESTORE_BUTTON_TYPE, "blue")
    if purge is None:
        return dmc.Group([restore, button("Purge", ADMIN_PURGE_BUTTON_TYPE, "red")], gap="xs")
    if purge.error is None:
        return dmc.Badge("Purging…", color="red", variant="light")
    failing = dmc.Badge("Purge failing", color="orange", variant="light")
    return dmc.Group([serve.tooltip(failing, label=purge.error, multiline=True), restore], gap="xs")


def _trash_row(
    label: str, entity_type: models.EntityType, item: _Trashed, *, purge: _Purging | None
) -> Component:
    """One entity in the Trash: what it is, when it was deleted and by whom, and what can be done with it now."""
    deleted_by = f" by user {item.deleted_by}" if item.deleted_by is not None else ""
    actions = _trash_actions(entity_type, item, purge)
    return dmc.Paper(
        dmc.Group(
            [
                dmc.Stack(
                    [
                        dmc.Text(f"{label} {item.id}", fw=600, size="sm"),
                        dmc.Text(f"deleted {item.deleted_at}{deleted_by}", c="dimmed", size="xs"),
                    ],
                    gap=2,
                ),
                actions,
            ],
            justify="space-between",
            wrap="nowrap",
        ),
        withBorder=True,
        radius="md",
        p="sm",
    )


_TRASH_PAGE_SIZE_PER_KIND = 25
"""
Cap per entity kind, not a global cap: a project's cascade can soft-delete thousands of artifact
rows in one go (every logged step of a training-heavy run), and rendering that many rows at once
is what made the trash tab unusable -- this keeps the DOM small (at most 4 * 25 rows) regardless
of how much history a single delete touched.
"""


def _render_trash_kind(
    label: str, entity_type: models.EntityType, items: list[_Trashed], purging: Mapping[str, str | None]
) -> Component:
    """
    One grouped section of the trash: a heading, then that kind's rows, those in `purging` (by purge key) marked so.

    Adds a "showing N most recent" note when the page cap was hit.
    """
    heading = f"{label}s ({len(items)}{'+' if len(items) == _TRASH_PAGE_SIZE_PER_KIND else ''})"
    return dmc.Stack(
        [
            dmc.Text(heading, fw=700, size="sm", tt="uppercase", c="dimmed"),
            *[
                _trash_row(label, entity_type, item, purge=_purge_of(_purge_key(entity_type, item), purging))
                for item in items
            ],
            *(
                [
                    dmc.Text(
                        f"Showing the {_TRASH_PAGE_SIZE_PER_KIND} most recently deleted -- "
                        "purge some to see older ones.",
                        c="dimmed",
                        size="xs",
                    )
                ]
                if len(items) == _TRASH_PAGE_SIZE_PER_KIND
                else []
            ),
        ],
        gap="xs",
    )


def _render_pending_purge_banner(tasks: TaskStore) -> Component | None:
    """
    An alert while purges or their blobs' deletions are queued: the custodian works through them in the background.

    `None` (rendered as nothing) when nothing is queued. What is queued stays queued across a restart, and the custodian
    picks it up on its own: there is nothing for an admin to resume.
    """
    purges, blobs = tasks.count_work(PurgeWork.ENTITY), tasks.count_work(PurgeWork.BLOB)
    if not purges and not blobs:
        return None
    queued = [
        *([f"{purges} purge{'s' if purges != 1 else ''}"] if purges else []),
        *([f"{blobs} artifact blob{'s' if blobs != 1 else ''} to delete"] if blobs else []),
    ]
    return dmc.Alert(
        dmc.Text(
            f"Queued: {' and '.join(queued)}. The background tasks work through them; see Background tasks for how far.",
            size="sm",
        ),
        color="blue",
        variant="light",
    )


def _render_trash(store: DataStore[...], tasks: TaskStore) -> Component:
    sections: list[Component] = []
    banner = _render_pending_purge_banner(tasks)
    if banner is not None:
        sections.append(banner)
    shown = {
        (label, entity_type): list(_list_deleted(store, entity_type, limit=_TRASH_PAGE_SIZE_PER_KIND))
        for label, entity_type in _TRASH_KINDS
    }
    # Which of the rows shown have a purge queued, and why each last failed: one read of the queue, of their keys alone.
    keys = (_purge_key(entity_type, item) for (_, entity_type), items in shown.items() for item in items)
    purging = tasks.queued_work(PurgeWork.ENTITY, [key for key in keys if key is not None])
    for (label, entity_type), items in shown.items():
        if items:
            sections.append(_render_trash_kind(label, entity_type, items, purging))
    if not sections:
        return dmc.Text("Nothing in the trash.", c="dimmed")
    return dmc.Stack(sections, gap="lg")


def _audit_action_color(action: models.AuditAction) -> str:
    """The color of an `action`'s badge."""
    match action:
        case models.AuditAction.SOFT_DELETE:
            return "orange"
        case models.AuditAction.RESTORE:
            return "teal"
        case models.AuditAction.PURGE:
            return "red"
        case models.AuditAction.MERGE:
            return "blue"


def _format_audit_details(details: str) -> str:
    """Cascade counts as `Experiment: 3, Run: 12` instead of a raw JSON blob."""
    parsed = cast("dict[str, int]", json.loads(details))
    if not parsed:
        return "-"
    return ", ".join(f"{k}: {v}" for k, v in parsed.items())


def _audit_log_row(entry: AuditLogEntry) -> Component:
    return dmc.TableTr(
        [
            dmc.TableTd(
                f"{entry.timestamp_utc.isoformat(sep=' ', timespec='seconds')} UTC",
                style={"whiteSpace": "nowrap"},
            ),
            dmc.TableTd(f"User #{entry.user_id}"),
            dmc.TableTd(
                dmc.Badge(
                    entry.action.value.replace("_", " "),
                    color=_audit_action_color(entry.action),
                    variant="light",
                    size="sm",
                )
            ),
            dmc.TableTd(f"{entry.entity_type.value.capitalize()} #{entry.entity_id}"),
            dmc.TableTd(_format_audit_details(entry.details), c="dimmed"),
        ]
    )


def _render_audit_log(store: DataStore[...], actor: User) -> Component:
    if not models.has_scope(actor, models.Scope.AUDIT_LOG_READ):
        return dmc.Text("You don't have permission to view the audit log.", c="dimmed")
    entries: list[AuditLogEntry] = list(store.list_audit_log(actor, limit=200))
    if not entries:
        return dmc.Text("No audit log entries yet.", c="dimmed")
    return dmc.Table(
        [
            dmc.TableThead(
                dmc.TableTr([dmc.TableTh(h) for h in ("Time", "User", "Action", "Entity", "Details")])
            ),
            dmc.TableTbody([_audit_log_row(entry) for entry in entries]),
        ],
        striped=True,
        highlightOnHover=True,
        withTableBorder=True,
        verticalSpacing="xs",
    )


class UserAction(StrEnum):
    """What an admin can do to a user from the Users tab."""

    ENABLE = "enable"
    DISABLE = "disable"
    GRANT_ADMIN = "grant-admin"
    REVOKE_ADMIN = "revoke-admin"


class _UserButton(_dash_helpers.TriggeredId):
    action: UserAction
    user: models.UserId


class _TrashItem(_dash_helpers.TriggeredId):
    """A trash row's Restore or Purge button, and the purge it asks to confirm."""

    entity_type: models.EntityType
    id: int


def apply_user_action(store: DataStore[...], user: User, action: UserAction) -> User:
    """`user`, with `action` applied (and stored)."""
    match action:
        # By hand, a disable is an admin's to undo: no sign-in through the identity provider enables them again.
        case UserAction.ENABLE:
            update: dict[str, Any] = {"disabled_at": None, "disabled_by_provider": False}
        case UserAction.DISABLE:
            update = {"disabled_at": pendulum.now(pendulum.UTC), "disabled_by_provider": False}
        # By hand, an admin is an admin's to undo, whatever group they are in: no sign-in takes it away again.
        case UserAction.GRANT_ADMIN:
            update = {"scopes": [*user.scopes, models.Scope.ALL], "admin_from_group": False}
        case UserAction.REVOKE_ADMIN:
            update = {
                "scopes": [s for s in user.scopes if s is not models.Scope.ALL],
                "admin_from_group": False,
            }
    return store.update_user(user.model_copy(update=update))


def _user_action_button(user: User, action: UserAction, label: str, *, disabled: bool) -> Component:
    return dmc.Button(
        label,
        id={"type": ADMIN_USER_ACTION_TYPE, "action": action.value, "user": user.id},
        size="xs",
        variant="light",
        color="red" if action in (UserAction.DISABLE, UserAction.REVOKE_ADMIN) else "blue",
        disabled=disabled,
    )


def _user_row(user: User, actor: User) -> Component:
    is_admin = models.Scope.ALL in user.scopes
    is_self = user.id == actor.id  # never lock yourself out
    return dmc.TableTr(
        [
            dmc.TableTd(dmc.Text(user.username, fw=600, size="sm")),
            dmc.TableTd(dmc.Text(user.email or "-", size="sm", c="dimmed")),
            dmc.TableTd(dmc.Badge(user.issuer, variant="light", color="gray", size="sm")),
            dmc.TableTd(
                dmc.Text(
                    "never"
                    if user.signed_in_at is None
                    else pendulum.instance(user.signed_in_at).diff_for_humans(),
                    size="sm",
                    c="dimmed",
                )
            ),
            dmc.TableTd(
                dmc.Group(
                    [
                        *(
                            [dmc.Badge("Admin", color="violet", variant="light", size="sm")]
                            if is_admin
                            else []
                        ),
                        *(
                            [
                                dmc.Badge(
                                    "Removed by identity provider"
                                    if user.disabled_by_provider
                                    else "Disabled",
                                    color="red",
                                    variant="light",
                                    size="sm",
                                )
                            ]
                            if user.disabled_at
                            else []
                        ),
                    ],
                    gap=4,
                )
            ),
            dmc.TableTd(
                dmc.Group(
                    [
                        _user_action_button(user, UserAction.ENABLE, "Enable", disabled=False)
                        if user.disabled_at
                        else _user_action_button(user, UserAction.DISABLE, "Disable", disabled=is_self),
                        _user_action_button(user, UserAction.REVOKE_ADMIN, "Remove admin", disabled=is_self)
                        if is_admin
                        else _user_action_button(user, UserAction.GRANT_ADMIN, "Make admin", disabled=False),
                    ],
                    gap="xs",
                    justify="flex-end",
                )
            ),
        ]
    )


def _render_users(store: DataStore[...], actor: User, admin_url: str | None) -> Component:
    if not models.has_scope(actor, models.Scope.USER_MANAGE):
        return dmc.Text("You don't have permission to manage users.", c="dimmed")
    add_users = (
        dmc.Anchor(
            dmc.Button("Add a user or reset a password", size="xs", leftSection=serve.icon(serve.Icon.ADD)),
            href=admin_url,
            refresh=True,
        )
        if admin_url is not None
        else dmc.Text("Users are created the first time they sign in.", size="sm", c="dimmed")
    )
    return dmc.Stack(
        [
            add_users,
            dmc.Table(
                [
                    dmc.TableThead(
                        dmc.TableTr(
                            [
                                dmc.TableTh(h)
                                for h in ("User", "Email", "Signs in via", "Last signed in", "", "")
                            ]
                        )
                    ),
                    dmc.TableTbody([_user_row(u, actor) for u in store.get_users()]),
                ],
                withTableBorder=True,
                verticalSpacing="xs",
            ),
        ],
        gap="md",
        align="flex-start",
    )


def _plugin_row(plugin: InstalledPlugin) -> Component:
    return dmc.Paper(
        dmc.Stack(
            [
                dmc.Text(plugin.name, fw=600, size="sm", ff="monospace"),
                *([dmc.Text(plugin.description, c="dimmed", size="xs")] if plugin.description else []),
            ],
            gap=2,
        ),
        withBorder=True,
        radius="md",
        p="sm",
    )


def _render_about(
    store: DataStore[...], actor: User, auth_provider_name: str, plugins: list[InstalledPlugin]
) -> Component:
    return dmc.Stack(
        [
            dmc.Paper(
                dmc.Stack(
                    [
                        dmc.Text("Application", fw=700, size="sm", tt="uppercase", c="dimmed"),
                        dmc.Group(
                            [
                                dmc.Text("dlboard version", size="sm"),
                                dmc.Badge(__version__, variant="light", size="sm"),
                            ]
                        ),
                        dmc.Group(
                            [dmc.Text("Signed in as", size="sm"), dmc.Text(actor.username, fw=600, size="sm")]
                        ),
                        dmc.Group(
                            [
                                dmc.Text("Auth provider", size="sm"),
                                dmc.Badge(auth_provider_name, variant="light", color="gray", size="sm"),
                            ]
                        ),
                        dmc.Group(
                            [
                                dmc.Text("Storage backend", size="sm"),
                                dmc.Badge(
                                    getattr(  # dlboard-ignore[forbid-string-ignore]
                                        store, "backend_name", store.__class__.__name__
                                    ),
                                    variant="light",
                                    color="gray",
                                    size="sm",
                                ),
                            ]
                        ),
                    ],
                    gap="xs",
                ),
                withBorder=True,
                radius="md",
                p="md",
            ),
            dmc.Stack(
                [
                    dmc.Text("Installed plugins", fw=700, size="sm", tt="uppercase", c="dimmed"),
                    *[_plugin_row(p) for p in plugins],
                ],
                gap="xs",
            ),
        ],
        gap="lg",
    )


def _admin_layout(tab: str) -> Component:
    return dmc.Container(
        [
            dmc.Title("Admin", order=2, fw=700, mb="md"),
            dmc.Tabs(
                [
                    dmc.TabsList(
                        [
                            dmc.TabsTab("Trash", value="trash"),
                            dmc.TabsTab("Audit Log", value="audit-log"),
                            dmc.TabsTab("Users", value="users"),
                            dmc.TabsTab("Background tasks", value="tasks"),
                            dmc.TabsTab("Leftovers", value=LEFTOVERS_TAB),
                            dmc.TabsTab("About", value="about"),
                        ]
                    ),
                    dmc.TabsPanel(html.Div(id=ADMIN_TRASH_CONTENT_ID), value="trash", pt="md"),
                    dmc.TabsPanel(html.Div(id=ADMIN_AUDIT_LOG_CONTENT_ID), value="audit-log", pt="md"),
                    dmc.TabsPanel(html.Div(id=ADMIN_USERS_CONTENT_ID), value="users", pt="md"),
                    dmc.TabsPanel(html.Div(id=ADMIN_TASKS_CONTENT_ID), value="tasks", pt="md"),
                    dmc.TabsPanel(leftovers_panel(), value=LEFTOVERS_TAB, pt="md"),
                    dmc.TabsPanel(html.Div(id=ADMIN_ABOUT_CONTENT_ID), value="about", pt="md"),
                ],
                id=ADMIN_TABS_ID,
                value=tab,
            ),
            dmc.Modal(
                id=ADMIN_PURGE_MODAL_ID,
                title="Permanently delete this?",
                opened=False,
                children=[
                    dmc.Text(
                        "This cannot be undone -- the item and everything under it will be "
                        "permanently removed, not just hidden."
                    ),
                    dmc.Group(
                        [
                            dmc.Button("Cancel", id=ADMIN_PURGE_CANCEL_ID, variant="default"),
                            dmc.Button("Purge permanently", id=ADMIN_PURGE_CONFIRM_ID, color="red"),
                        ],
                        justify="flex-end",
                        mt="sm",
                    ),
                ],
            ),
            Store(id=ADMIN_PENDING_PURGE_STORE_ID),
            dmc.NotificationContainer(id=ADMIN_NOTIFY_ID),
        ],
        size="lg",
        py="xl",
    )


def _register_tab_callbacks(app: Dash) -> None:
    _dash_helpers.register_tab_url(app, ADMIN_TABS_ID)

    @app.callback(
        Output(ADMIN_TRASH_CONTENT_ID, "children"),
        Input(ADMIN_TABS_ID, "value"),
    )
    def render_trash_tab(tab: str) -> Component:
        if tab != "trash":
            raise PreventUpdate
        try:
            return _render_trash(serve.get_data_store(), get_task_store())
        except PermissionError:
            return dmc.Text("You don't have permission to view the trash.", c="dimmed")

    @app.callback(
        Output(ADMIN_AUDIT_LOG_CONTENT_ID, "children"),
        Input(ADMIN_TABS_ID, "value"),
    )
    def render_audit_log_tab(tab: str) -> Component:
        if tab != "audit-log":
            raise PreventUpdate
        store = serve.get_data_store()
        return _render_audit_log(store, serve.get_current_user())

    @app.callback(
        Output(ADMIN_USERS_CONTENT_ID, "children"),
        Input(ADMIN_TABS_ID, "value"),
    )
    def render_users_tab(tab: str) -> Component:
        if tab != "users":
            raise PreventUpdate
        return _render_users(
            serve.get_data_store(), serve.get_current_user(), serve.get_auth_provider().admin_url
        )

    @app.callback(
        Output(ADMIN_ABOUT_CONTENT_ID, "children"),
        Input(ADMIN_TABS_ID, "value"),
    )
    def render_about_tab(tab: str) -> Component:
        if tab != "about":
            raise PreventUpdate
        store = serve.get_data_store()
        auth_provider_name = serve.get_auth_provider().__class__.__name__
        return _render_about(
            store, serve.get_current_user(), auth_provider_name, serve.get_installed_plugins()
        )


def _register_tasks_tab(app: Dash) -> None:
    @app.callback(
        Output(ADMIN_TASKS_CONTENT_ID, "children"),
        Input(ADMIN_TABS_ID, "value"),
    )
    def render_tasks_tab(tab: str) -> Component:
        if tab != "tasks":
            raise PreventUpdate
        try:
            return render_background_tasks(get_task_store(), registered_tasks(current_dash_app()))
        except PermissionError:
            return dmc.Text("You don't have permission to view background tasks.", c="dimmed")


def _register_restore_callback(app: Dash) -> None:
    # Hard-reloads back to `/admin` rather than re-rendering `ADMIN_TRASH_CONTENT_ID` in place:
    # that container holds the very pattern-matched Restore buttons this callback's `Input`
    # listens to (`ALL`), so an in-place re-render changes the matched-component set on every
    # firing, which makes Dash re-invoke the callback again -- a runaway render loop that hangs
    # the browser. A full reload sidesteps the self-reference entirely.
    @app.callback(
        Output(constants.LOCATION_ID, "href", allow_duplicate=True),
        Output(constants.LOCATION_ID, "refresh", allow_duplicate=True),
        Output(ADMIN_NOTIFY_ID, "sendNotifications", allow_duplicate=True),
        Input({"type": ADMIN_RESTORE_BUTTON_TYPE, "entity_type": ALL, "id": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def restore_entity(_n_clicks_list: list[int]) -> tuple[Any, Any, Any]:
        item = _dash_helpers.require_triggered_id(_TrashItem)
        entity_type, entity_id = item.entity_type, item.id

        store = serve.get_data_store()
        actor = serve.get_current_user()
        try:
            _restore(store, entity_type, entity_id, actor)
        except (ValueError, PermissionError) as refused:
            _log.exception("Failed to restore %s %s", entity_type, entity_id)
            return (
                no_update,
                no_update,
                _dash_helpers.notice("Not restored", str(refused), color=_dash_helpers.NoticeColor.RED),
            )
        return relative_path("/admin"), True, no_update


def _register_purge_callbacks(app: Dash) -> None:
    @app.callback(
        Output(ADMIN_PURGE_MODAL_ID, "opened", allow_duplicate=True),
        Output(ADMIN_PENDING_PURGE_STORE_ID, "data"),
        Input({"type": ADMIN_PURGE_BUTTON_TYPE, "entity_type": ALL, "id": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def open_purge_modal(_n_clicks_list: list[int]) -> tuple[bool, dict[str, Any]]:
        return True, _dash_helpers.require_triggered_id(_TrashItem).model_dump(mode="json")

    @app.callback(
        Output(ADMIN_PURGE_MODAL_ID, "opened", allow_duplicate=True),
        Input(ADMIN_PURGE_CANCEL_ID, "n_clicks"),
        prevent_initial_call=True,
    )
    def cancel_purge(n_clicks: int) -> bool:
        if not n_clicks:
            raise PreventUpdate
        return False

    # Hard-reloads back to the Trash rather than re-rendering the trash list in place -- keeps this
    # symmetric with `restore_entity`, and avoids any similar reliance on in-place reconciliation
    # of dynamically-rendered content. The row it reloads to says its purge is under way.
    @app.callback(
        Output(ADMIN_PURGE_MODAL_ID, "opened", allow_duplicate=True),
        Output(constants.LOCATION_ID, "href", allow_duplicate=True),
        Output(constants.LOCATION_ID, "refresh", allow_duplicate=True),
        Output(ADMIN_NOTIFY_ID, "sendNotifications", allow_duplicate=True),
        Input(ADMIN_PURGE_CONFIRM_ID, "n_clicks"),
        State(ADMIN_PENDING_PURGE_STORE_ID, "data"),
        prevent_initial_call=True,
        running=_dash_helpers.busy_while_running(ADMIN_PURGE_CONFIRM_ID),
    )
    def confirm_purge(n_clicks: int, pending: dict[str, Any] | None) -> tuple[bool, Any, Any, Any]:
        if not n_clicks or not pending:
            raise PreventUpdate
        item = _TrashItem.model_validate(pending)
        entity_type, entity_id = item.entity_type, item.id

        # Queued for the custodian, which purges it as the admin who asked, off this request (#429): a large purge (a
        # run of thousands of artifacts) takes far longer than a request should wait. Asking twice queues it once.
        try:
            get_task_store().enqueue_work(
                [entity_purge(entity_type, entity_id, requested_by=serve.get_current_user().id)]
            )
        except PermissionError as refused:
            _log.exception("Not allowed to purge %s %s", entity_type, entity_id)
            return (
                False,
                no_update,
                no_update,
                _dash_helpers.notice("Not purged", str(refused), color=_dash_helpers.NoticeColor.RED),
            )
        return False, relative_path("/admin?tab=trash"), True, no_update


def _register_user_action_callback(app: Dash) -> None:
    # Hard-reloads (back to the Users tab) for the same reason `restore_entity` does.
    @app.callback(
        Output(constants.LOCATION_ID, "href", allow_duplicate=True),
        Output(constants.LOCATION_ID, "refresh", allow_duplicate=True),
        Output(ADMIN_NOTIFY_ID, "sendNotifications", allow_duplicate=True),
        Input({"type": ADMIN_USER_ACTION_TYPE, "action": ALL, "user": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def act_on_user(_n_clicks_list: list[int]) -> tuple[Any, Any, Any]:
        clicked = _dash_helpers.require_triggered_id(_UserButton)
        store = serve.get_data_store()
        user, action = store.get_user(clicked.user), clicked.action
        if user is None:
            return (
                no_update,
                no_update,
                _dash_helpers.notice(
                    "Not changed", "That user is gone.", color=_dash_helpers.NoticeColor.RED
                ),
            )
        if action in (UserAction.DISABLE, UserAction.REVOKE_ADMIN) and user == serve.get_current_user():
            why = "You can't disable yourself, or take away your own admin: ask another admin."
            return (
                no_update,
                no_update,
                _dash_helpers.notice("Not changed", why, color=_dash_helpers.NoticeColor.RED),
            )
        apply_user_action(store, user, action)
        return relative_path("/admin?tab=users"), True, no_update


def register(app: Dash) -> None:
    """An admin page: Trash (restore/purge), Audit Log, Users, Background tasks, Leftovers and About tabs."""

    @app.callback(
        Output(PAGE_ADMIN_ID, component_property="children"),
        Input(ADMIN_INITIAL_TAB_ID, "data"),
    )
    def layout(tab: str | None) -> Component:
        return _admin_layout(tab or "trash")

    _register_tab_callbacks(app)
    _register_tasks_tab(app)
    register_leftovers_tab(app, ADMIN_TABS_ID)
    _register_restore_callback(app)
    _register_purge_callbacks(app)
    _register_user_action_callback(app)
