"""
Personal views of an experiment page: named copies of its panels and settings, one user's own.

The shared page is what everyone sees. A view starts as a copy of whatever the page looks like
right now and from then on is edited on its own -- rearranging, filtering runs or retitling charts
in a view never changes the shared page, nor anyone else's view. The active view is part of the
URL (`?view=<id>`), so it survives a reload and can be bookmarked or sent to someone.

A view doesn't have to be created up front, either: every edit anywhere on this page goes through
`_page_repository.save_page`, which branches into a new view of your own the moment you edit
something you don't already own (the shared page, or someone else's view) -- so pruning the shared
page down to "just one chart type" never touches what anyone else sees, even mid-experiment, with
no separate "duplicate this view" step first. `sync_view_after_edit`/`sync_view_url.js`, below, are what
make that branch show up in the picker and the URL without a page reload.

The shared page changes in one way alone: an editor of the project picks "Make this the shared view…" in a view of their
own, and is asked first (`_page_repository.make_shared`).

Views can also be renamed, and exported as JSON and imported back (into this or another
experiment), validated by `ViewFile` on the way in.
"""

from __future__ import annotations

import typing
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, cast

import dash_mantine_components as dmc
from dash import Input, NoUpdate, Output, State, html, no_update
from dash.dcc import Store
from dash.exceptions import PreventUpdate
from pydantic import BaseModel, TypeAdapter, ValidationError

from dlboard import models
from dlboard.serve import ClientsideScript, Icon, get_current_user, get_data_store, icon, tooltip
from dlboard.serve import _constants as constants
from dlboard.serve._component_ids import ButtonId, DivId, ModalId, StoreId, ValueId
from dlboard.serve._pages._dash_helpers import NoticeColor, busy_while_running, notice
from dlboard.serve._pages._delete_confirm import (
    DeleteConfirmIds,
    delete_confirm_modal,
    register_delete_callbacks,
)
from dlboard.serve._pages._experiment import _ids as ids
from dlboard.serve._pages._experiment import _page_model as page_model
from dlboard.serve._pages._experiment import _page_repository as page_repository
from dlboard.serve._pages._sharing import sharing_switch
from dlboard.serve._url import relative_path

if TYPE_CHECKING:
    from dash import Dash
    from dash.development.base_component import Component

    from dlboard.models import DataStore

SHARED_VIEW: typing.Final = "shared"
"""The picker's value for the shared page (a view's value is its id)."""

VIEW_SELECT_ID: ValueId[ids.ExperimentPage] = ValueId("view-select")
VIEW_SYNC_REQUEST_ID: StoreId[ids.ExperimentPage] = StoreId("view-sync-request")
"""The page of an experiment the browser holds, as `gate_view_sync.js` passes it on to the callback that syncs the picker with it."""
VIEW_NAV_SUPPRESS_ID: StoreId[ids.ExperimentPage] = StoreId("view-nav-suppress")
"""
One-shot flag: `sync_view_after_edit` sets it right before writing `VIEW_SELECT_ID.value` itself
(not from a real pick), so `_register_switching`'s navigate-on-select callback -- which can't
otherwise tell "the user picked a view" from "an edit just branched into one" apart, since both
show up as the exact same prop change -- knows to skip navigating that once instead of pushing a
reload-triggering `?view=` change out from under whatever the edit itself already did.
"""
VIEW_NOTIFY_ID: DivId[ids.ExperimentPage] = DivId("view-notify")
"""Toasts about views."""
VIEW_FORKED_MODAL_ID: ModalId[ids.ExperimentPage] = ModalId("view-forked-modal")
"""
What an edit that branched into a new view of your own opens (#735): that it did, and Keep or Undo. It can't be closed
any other way, so a view is never made without your saying it may stay.
"""
VIEW_FORKED_TEXT_ID: DivId[ids.ExperimentPage] = DivId("view-forked-text")
VIEW_FORKED_ID: StoreId[ids.ExperimentPage] = StoreId("view-forked")
"""The branch the modal asks about (`Forked`): what Undo deletes, and the view it goes back to."""
VIEW_FORK_KEEP_ID: ButtonId[ids.ExperimentPage] = ButtonId("view-fork-keep")
VIEW_FORK_UNDO_ID: ButtonId[ids.ExperimentPage] = ButtonId("view-fork-undo")
VIEW_DUPLICATED_ID: StoreId[ids.ExperimentPage] = StoreId("view-duplicated")
"""
One-shot flag: "Duplicate this view" sets it alongside its new page, so `sync_view_after_edit` -- which
sees that new page exactly as it sees an edit branching into one -- knows you named this one
yourself and asks nothing about it.
"""
VIEW_FORK_HINT_ID: DivId[ids.ExperimentPage] = DivId("view-fork-hint")
"""The "edits save to a copy" badge, shown only while the page on screen isn't yours."""
VIEW_MENU_ID: DivId[ids.ExperimentPage] = DivId("view-menu-dropdown")
"""
The actions menu's dropdown. Its `className` says whether you own the view on screen, which
`_experiment_page_hover.css` uses to show or hide the owner-only items (rename, delete). It's a
class rather than a rebuilt menu so `sync_view_after_edit` can update it when an edit branches
into a view of your own, with no reload.
"""
SHARE_VIEW_SWITCH_ID: ValueId[ids.ExperimentPage] = ValueId("share-view-switch")
"""The view's Private/Shared switch (`sharing_switch`), beside the picker: flips its `shared` flag."""
SHARE_VIEW_SWITCH_WRAP_ID: DivId[ids.ExperimentPage] = DivId("share-view-switch-wrap")
"""What holds the switch: shown only while the view on screen is yours, as `VIEW_FORK_HINT_ID` is only while it isn't."""
DUPLICATE_VIEW_OPEN_ID: ButtonId[ids.ExperimentPage] = ButtonId("duplicate-view-open")
DUPLICATE_VIEW_MODAL_ID: ModalId[ids.ExperimentPage] = ModalId("duplicate-view-modal")
DUPLICATE_VIEW_NAME_ID: ValueId[ids.ExperimentPage] = ValueId("duplicate-view-name")
DUPLICATE_VIEW_CONFIRM_ID: ButtonId[ids.ExperimentPage] = ButtonId("duplicate-view-confirm")
PUBLISH_VIEW_OPEN_ID: ButtonId[ids.ExperimentPage] = ButtonId("publish-view-open")
PUBLISH_VIEW_MODAL_ID: ModalId[ids.ExperimentPage] = ModalId("publish-view-modal")
PUBLISH_VIEW_CONFIRM_ID: ButtonId[ids.ExperimentPage] = ButtonId("publish-view-confirm")
RENAME_VIEW_OPEN_ID: ButtonId[ids.ExperimentPage] = ButtonId("rename-view-open")
RENAME_VIEW_MODAL_ID: ModalId[ids.ExperimentPage] = ModalId("rename-view-modal")
RENAME_VIEW_NAME_ID: ValueId[ids.ExperimentPage] = ValueId("rename-view-name")
RENAME_VIEW_CONFIRM_ID: ButtonId[ids.ExperimentPage] = ButtonId("rename-view-confirm")
EXPORT_VIEW_OPEN_ID: ButtonId[ids.ExperimentPage] = ButtonId("export-view-open")
EXPORT_VIEW_MODAL_ID: ModalId[ids.ExperimentPage] = ModalId("export-view-modal")
EXPORT_VIEW_BODY_ID: DivId[ids.ExperimentPage] = DivId("export-view-body")
IMPORT_VIEW_OPEN_ID: ButtonId[ids.ExperimentPage] = ButtonId("import-view-open")
IMPORT_VIEW_MODAL_ID: ModalId[ids.ExperimentPage] = ModalId("import-view-modal")
IMPORT_VIEW_JSON_ID: ValueId[ids.ExperimentPage] = ValueId("import-view-json")
IMPORT_VIEW_CONFIRM_ID: ButtonId[ids.ExperimentPage] = ButtonId("import-view-confirm")

DELETE_VIEW_IDS = DeleteConfirmIds(
    button=ButtonId[ids.ExperimentPage]("delete-view-button"),
    modal=ModalId[ids.ExperimentPage]("delete-view-modal"),
    confirm=ButtonId[ids.ExperimentPage]("delete-view-confirm"),
    cancel=ButtonId[ids.ExperimentPage]("delete-view-cancel"),
)

_NAVIGATE_JS = ClientsideScript(Path(__file__).with_name("view_navigate.js"))
_OPEN_ON_CLICK_JS = ClientsideScript(Path(__file__).with_name("open_on_click.js"))
_SYNC_VIEW_URL_JS = ClientsideScript(Path(__file__).with_name("sync_view_url.js"))
_GATE_VIEW_SYNC_JS = ClientsideScript(Path(__file__).with_name("gate_view_sync.js"))


class ViewFile(BaseModel, extra="forbid"):
    """A view's portable contents: what "Export" writes and "Import" reads back (and validates)."""

    dlboard_view: Literal[1] = 1
    """Format version, so a future format change can recognize (and migrate) an old file."""

    name: str
    panels: list[models.PanelInstance[Any, Any]]
    page_settings: dict[
        str, int | float | bool | str | list[str] | list[int] | dict[str, models.SettingValue] | None
    ] = {}

    @classmethod
    def of(cls, page: models.NewPage[Any, Any], *, name: str) -> ViewFile:
        return cls(name=name, panels=page.panels, page_settings=page.page_settings)


class Forked(BaseModel, frozen=True, extra="forbid"):
    """An edit's branch into a new view of your own, as `VIEW_FORKED_ID` holds it until you keep it or undo it."""

    view_id: models.ViewId
    """The new view."""
    source_view_id: models.ViewId | None
    """The view it was branched from, which Undo goes back to: `None` for the shared page."""


class _ViewOption(BaseModel, frozen=True, extra="ignore"):
    """One of the view picker's options, as the browser holds them."""

    value: str
    label: str


_VIEW_OPTIONS: typing.Final = TypeAdapter(list[_ViewOption])


def _label_of(options: list[dict[str, str]], value: str, default: str) -> str:
    """The name the view picker shows for `value`, read from its options as the browser holds them; else `default`."""
    return next((o.label for o in _VIEW_OPTIONS.validate_python(options) if o.value == value), default)


def _options(
    store: DataStore[...],
    experiment_id: models.ExperimentId,
    *,
    foreign_view: tuple[models.ViewId, str] | None = None,
) -> list[dict[str, str]]:
    """
    The picker's options: the shared page, then every view *you* own.

    `foreign_view` (the id and name of a view you're currently looking at but don't own, reached by
    a link someone else sent you) is appended too, if it isn't already one of your own -- otherwise
    the picker would have nothing to show for the view you're actually on.
    """
    views = store.list_views(experiment_id, get_current_user().id)
    options = [
        {"value": SHARED_VIEW, "label": "Shared view"},
        *({"value": str(v.id), "label": v.name} for v in views),
    ]
    if foreign_view is not None and not any(o["value"] == str(foreign_view[0]) for o in options):
        options.append({"value": str(foreign_view[0]), "label": foreign_view[1]})
    return options


def resolve_view_id(
    store: DataStore[...], experiment_id: models.ExperimentId, requested: str | None
) -> models.ViewId | None:
    """The id of the view a `?view=` value names, if it's really a view of this experiment."""
    if not requested or not requested.isdigit():
        return None
    view = store.get_view(page_model.BasicExperimentPage, models.ViewId(int(requested)))
    return view.id if view is not None and view.experiment_id == experiment_id else None


def _menu_class(*, is_owner: bool) -> str:
    return "dl-view-owned" if is_owner else ""


def _fork_hint_style(*, is_owner: bool) -> dict[str, str]:
    """Always in the layout (a callback writes to it), just hidden once the page on screen is yours."""
    return {"display": "none"} if is_owner else {}


def _share_switch_style(*, is_owner: bool) -> dict[str, str]:
    """Always in the layout too, and shown just while the page on screen is yours: only its owner shares a view."""
    return {} if is_owner else {"display": "none"}


def view_controls(
    store: DataStore[...],
    experiment_id: models.ExperimentId,
    page: page_model.BasicExperimentPage,
    *,
    role: models.ProjectRole | None,
) -> Component:
    """
    The header's view picker and its actions menu (rename/delete included, in a view of your own), showing `page`.

    Nobody owns the shared page, and someone else's view isn't yours: editing either still works,
    it just branches you into a view of your own the moment you make a change (see `_page_repository.save_page`) rather
    than letting you rename, share or delete theirs. Making your view the shared one is offered to who may change that: an
    editor of the project. A view that isn't yours is listed in the picker by its own name
    (`_options`'s `foreign_view`), since it isn't among yours or the shared ones.
    """
    view_id = None if page.owner_id is None else page.id
    is_owner = page.owner_id == get_current_user().id
    can_publish = role is not None and role.includes(models.ProjectRole.EDITOR)
    view_name, is_shared = page.name, page.shared
    owner_only = "dl-view-owner-only"
    return dmc.Group(
        [
            dmc.Select(
                id=VIEW_SELECT_ID,
                data=_options(
                    store,
                    experiment_id,
                    foreign_view=(view_id, view_name or "") if view_id is not None and not is_owner else None,
                ),
                value=str(view_id) if view_id is not None else SHARED_VIEW,
                allowDeselect=False,
                size="xs",
                w=180,
                **cast("dict[str, Any]", {"aria-label": "View"}),
            ),
            # The wrapper (not the badge) is what's hidden: a hidden badge inside its tooltip still
            # left a gap in this group, nudging the picker 4px left on every view you own.
            html.Div(
                tooltip(
                    dmc.Badge("Edits save to a copy", variant="light", color="gray", size="sm"),
                    label="This view isn't yours, so your first change is saved as a new view of your own. "
                    "The original stays as it is.",
                    multiline=True,
                    width=260,
                ),
                id=VIEW_FORK_HINT_ID,
                style=_fork_hint_style(is_owner=is_owner),
            ),
            html.Div(
                sharing_switch(SHARE_VIEW_SWITCH_ID, shared=is_shared, noun="view"),
                id=SHARE_VIEW_SWITCH_WRAP_ID,
                style=_share_switch_style(is_owner=is_owner),
            ),
            dmc.Menu(
                [
                    dmc.MenuTarget(
                        dmc.ActionIcon(
                            icon(Icon.MORE),
                            variant="subtle",
                            color="gray",
                            **cast("dict[str, Any]", {"aria-label": "View actions"}),
                        )
                    ),
                    dmc.MenuDropdown(
                        [
                            dmc.MenuItem(
                                "Rename this view…",
                                id=RENAME_VIEW_OPEN_ID,
                                leftSection=icon(Icon.EDIT),
                                className=owner_only,
                            ),
                            dmc.MenuItem(
                                "Duplicate this view…", id=DUPLICATE_VIEW_OPEN_ID, leftSection=icon(Icon.COPY)
                            ),
                            *(
                                [
                                    dmc.MenuItem(
                                        "Make this the shared view…",
                                        id=PUBLISH_VIEW_OPEN_ID,
                                        leftSection=icon(Icon.SHARED),
                                        className=owner_only,
                                    )
                                ]
                                if can_publish
                                else []
                            ),
                            dmc.MenuItem(
                                "Export as JSON", id=EXPORT_VIEW_OPEN_ID, leftSection=icon(Icon.EXPORT)
                            ),
                            dmc.MenuItem(
                                "Import from JSON…", id=IMPORT_VIEW_OPEN_ID, leftSection=icon(Icon.IMPORT)
                            ),
                            dmc.MenuDivider(className=owner_only),
                            dmc.MenuItem(
                                "Delete this view…",
                                id=DELETE_VIEW_IDS.button,
                                leftSection=icon(Icon.DELETE),
                                color="red",
                                className=owner_only,
                            ),
                        ],
                        id=VIEW_MENU_ID,
                        className=_menu_class(is_owner=is_owner),
                    ),
                ],
                position="bottom-end",
            ),
            delete_confirm_modal(
                DELETE_VIEW_IDS,
                entity_noun="view",
                body="This deletes your view for good. The shared view and everyone else's views "
                "are left as they are.",
            ),
            _duplicate_modal(),
            _rename_modal(),
            _publish_modal(),
            _export_modal(),
            _import_modal(),
            _forked_modal(),
            Store(id=VIEW_FORKED_ID, data=None),
            Store(id=VIEW_NAV_SUPPRESS_ID, data=False),
            Store(id=VIEW_DUPLICATED_ID, data=False),
            dmc.NotificationContainer(id=VIEW_NOTIFY_ID),
        ],
        gap=4,
        wrap="nowrap",
    )


def _duplicate_modal() -> dmc.Modal:
    return dmc.Modal(
        id=DUPLICATE_VIEW_MODAL_ID,
        title="Duplicate this view",
        opened=False,
        children=dmc.Stack(
            [
                dmc.Text(
                    "Copies the page as it looks now into a new view of your own. Changes you make in the "
                    "copy won't affect the original.",
                    size="sm",
                    c="dimmed",
                ),
                dmc.TextInput(
                    id=DUPLICATE_VIEW_NAME_ID,
                    placeholder="View name",
                    **cast("dict[str, Any]", {"data-autofocus": True, "aria-label": "View name"}),
                ),
                dmc.Group(dmc.Button("Duplicate", id=DUPLICATE_VIEW_CONFIRM_ID), justify="flex-end"),
            ]
        ),
    )


def _forked_modal() -> dmc.Modal:
    return dmc.Modal(
        id=VIEW_FORKED_MODAL_ID,
        title="Saved to a new view of your own",
        opened=False,
        closeOnClickOutside=False,
        closeOnEscape=False,
        withCloseButton=False,
        children=dmc.Stack(
            [
                dmc.Text(id=VIEW_FORKED_TEXT_ID, size="sm"),
                dmc.Group(
                    [
                        dmc.Button("Undo", id=VIEW_FORK_UNDO_ID, variant="default"),
                        dmc.Button("Keep my view", id=VIEW_FORK_KEEP_ID),
                    ],
                    justify="flex-end",
                ),
            ]
        ),
    )


def _rename_modal() -> dmc.Modal:
    return dmc.Modal(
        id=RENAME_VIEW_MODAL_ID,
        title="Rename this view",
        opened=False,
        children=dmc.Stack(
            [
                dmc.TextInput(
                    id=RENAME_VIEW_NAME_ID,
                    placeholder="View name",
                    **cast("dict[str, Any]", {"data-autofocus": True, "aria-label": "View name"}),
                ),
                dmc.Group(dmc.Button("Save name", id=RENAME_VIEW_CONFIRM_ID), justify="flex-end"),
            ]
        ),
    )


def _publish_modal() -> dmc.Modal:
    return dmc.Modal(
        id=PUBLISH_VIEW_MODAL_ID,
        title="Make this the shared view?",
        opened=False,
        children=dmc.Stack(
            [
                dmc.Text(
                    "Everyone who opens this experiment will see what this view shows: its panels and charts, the runs "
                    "it leaves out, and its columns. It replaces the shared view as it is now, which can't be brought "
                    "back: duplicate that one first to keep it.",
                    size="sm",
                ),
                dmc.Text(
                    "This view stays yours, and changing it later leaves the shared one as it is.",
                    size="sm",
                    c="dimmed",
                ),
                dmc.Group(
                    dmc.Button("Replace the shared view", id=PUBLISH_VIEW_CONFIRM_ID), justify="flex-end"
                ),
            ]
        ),
    )


def _export_modal() -> dmc.Modal:
    return dmc.Modal(
        id=EXPORT_VIEW_MODAL_ID,
        title="Export as JSON",
        size="lg",
        opened=False,
        children=html.Div(id=EXPORT_VIEW_BODY_ID),
    )


def _import_modal() -> dmc.Modal:
    return dmc.Modal(
        id=IMPORT_VIEW_MODAL_ID,
        title="Import a view from JSON",
        size="lg",
        opened=False,
        children=dmc.Stack(
            [
                dmc.Textarea(
                    id=IMPORT_VIEW_JSON_ID,
                    placeholder="Paste an exported view here",
                    autosize=True,
                    minRows=6,
                    maxRows=16,
                    ff="monospace",
                ),
                dmc.Group(dmc.Button("Import as a new view", id=IMPORT_VIEW_CONFIRM_ID), justify="flex-end"),
            ]
        ),
    )


def _create_view(
    store: DataStore[...], experiment_id: models.ExperimentId, view: ViewFile
) -> models.Page[Any, Any]:
    """Save `view` as the current user's."""
    return store.create_view(
        page_model.BasicExperimentPage,
        models.NewPage[Any, Any](
            experiment_id=experiment_id,
            owner_id=get_current_user().id,
            name=view.name,
            panels=view.panels,
            page_settings=view.page_settings,
        ),
    )


def _register_switching(app: Dash) -> None:
    # Switching views is a client-side navigation to `?view=` (or back to no view), like a link.
    app.clientside_callback(
        _NAVIGATE_JS.source,
        Output(ids.STATE_VIEW_ID, "data"),
        Output(VIEW_NAV_SUPPRESS_ID, "data", allow_duplicate=True),
        Input(VIEW_SELECT_ID, "value"),
        State(ids.STATE_VIEW_ID, "data"),
        State(VIEW_NAV_SUPPRESS_ID, "data"),
        State(constants.LOCATION_ID, "search"),
        prevent_initial_call=True,
    )

    for opener, modal in [
        (DUPLICATE_VIEW_OPEN_ID, DUPLICATE_VIEW_MODAL_ID),
        (IMPORT_VIEW_OPEN_ID, IMPORT_VIEW_MODAL_ID),
        (PUBLISH_VIEW_OPEN_ID, PUBLISH_VIEW_MODAL_ID),
    ]:
        app.clientside_callback(
            _OPEN_ON_CLICK_JS.source,
            Output(modal, "opened", allow_duplicate=True),
            Input(opener, "n_clicks"),
            prevent_initial_call=True,
        )


class _Duplicated(NamedTuple):
    """What `duplicate_view` writes, in the order of its outputs: whatever it leaves out stays as it was."""

    page_json: str | NoUpdate = no_update
    opened: bool | NoUpdate = no_update
    error: str | None = None
    name: str | NoUpdate = no_update
    duplicated: bool | NoUpdate = no_update


def _register_duplicate(app: Dash) -> None:
    # The new view looks exactly like the page on screen, so there's nothing to re-render: writing
    # it to `STATE_PAGE_STORAGE` hands off to `sync_view_after_edit`, the same as an edit branching
    # into a view of your own, which catches the picker, menu and URL up without a reload.
    @app.callback(
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(DUPLICATE_VIEW_MODAL_ID, "opened", allow_duplicate=True),
        Output(DUPLICATE_VIEW_NAME_ID, "error"),
        Output(DUPLICATE_VIEW_NAME_ID, "value"),
        Output(VIEW_DUPLICATED_ID, "data", allow_duplicate=True),
        Input(DUPLICATE_VIEW_CONFIRM_ID, "n_clicks"),
        Input(DUPLICATE_VIEW_NAME_ID, "n_submit"),
        State(DUPLICATE_VIEW_NAME_ID, "value"),
        State(ids.STATE_PAGE_STORAGE, "data"),
        State(constants.STATE_EXPERIMENT_ID, "data"),
        prevent_initial_call=True,
    )
    def duplicate_view(
        n_clicks: int | None,
        n_submit: int | None,
        name: str | None,
        page_json: str,
        experiment_id: models.ExperimentId,
    ) -> _Duplicated:
        if not n_clicks and not n_submit:
            raise PreventUpdate
        if not name or not name.strip():
            return _Duplicated(error="Give the view a name")
        page = page_model.BasicExperimentPage.model_validate_json(page_json)
        created = _create_view(get_data_store(), experiment_id, ViewFile.of(page, name=name.strip()))
        return _Duplicated(page_json=created.model_dump_json(), opened=False, name="", duplicated=True)


def _register_rename(app: Dash) -> None:
    @app.callback(
        Output(RENAME_VIEW_MODAL_ID, "opened", allow_duplicate=True),
        Output(RENAME_VIEW_NAME_ID, "value"),
        Input(RENAME_VIEW_OPEN_ID, "n_clicks"),
        State(VIEW_SELECT_ID, "value"),
        State(VIEW_SELECT_ID, "data"),
        prevent_initial_call=True,
    )
    def open_rename_view(n_clicks: int | None, value: str, options: list[dict[str, str]]) -> tuple[bool, str]:
        if not n_clicks:
            raise PreventUpdate
        current_name = _label_of(options, value, "")
        return True, current_name

    @app.callback(
        Output(VIEW_SELECT_ID, "data", allow_duplicate=True),
        Output(RENAME_VIEW_MODAL_ID, "opened", allow_duplicate=True),
        Output(RENAME_VIEW_NAME_ID, "error"),
        Input(RENAME_VIEW_CONFIRM_ID, "n_clicks"),
        Input(RENAME_VIEW_NAME_ID, "n_submit"),
        State(RENAME_VIEW_NAME_ID, "value"),
        State(ids.STATE_VIEW_ID, "data"),
        State(constants.STATE_EXPERIMENT_ID, "data"),
        prevent_initial_call=True,
    )
    def rename_view(
        n_clicks: int | None,
        n_submit: int | None,
        name: str | None,
        view_id: models.ViewId | None,
        experiment_id: models.ExperimentId,
    ) -> tuple[Any, bool | NoUpdate, str | None]:
        if not n_clicks and not n_submit:
            raise PreventUpdate
        if not name or not name.strip():
            return no_update, no_update, "Give the view a name"
        if view_id is None:
            raise PreventUpdate
        store = get_data_store()
        # Defensive, not just decorative -- `view_controls` only *shows* this to a view's owner,
        # but the callback itself is reachable regardless, so it checks again before writing.
        view = store.get_view(page_model.BasicExperimentPage, view_id)
        if view is None or view.owner_id != get_current_user().id:
            return no_update, no_update, "This view is gone, or no longer yours to rename."
        store.update_page(view.model_copy(update={"name": name.strip()}))
        return _options(store, experiment_id), False, None


def _register_share_toggle(app: Dash) -> None:
    @app.callback(
        Output(VIEW_NOTIFY_ID, "sendNotifications", allow_duplicate=True),
        Input(SHARE_VIEW_SWITCH_ID, "checked"),
        State(ids.STATE_VIEW_ID, "data"),
        prevent_initial_call=True,
    )
    def toggle_share(checked: bool | None, view_id: models.ViewId | None) -> Any:  # noqa: ANN401, FBT001 -- a notice, or none
        """
        Share the view on screen, or stop: whichever way the switch was flipped.

        Also called when `sync_view_after_edit` sets the switch to say how a view an edit branched into is (private),
        which writes nothing: the view already is.
        """
        if checked is None or view_id is None:
            raise PreventUpdate
        store = get_data_store()
        # Defensive, not just decorative -- `view_controls` only *shows* this to a view's owner,
        # but the callback itself is reachable regardless, so it checks again before writing.
        view = store.get_view(page_model.BasicExperimentPage, view_id)
        if view is None or view.owner_id != get_current_user().id:
            return notice("Not shared", "This view is gone, or no longer yours to share.")
        if view.shared == checked:
            raise PreventUpdate
        store.update_page(view.model_copy(update={"shared": checked}))
        return no_update


def _register_publish(app: Dash) -> None:
    @app.callback(
        Output(PUBLISH_VIEW_MODAL_ID, "opened", allow_duplicate=True),
        Output(VIEW_NOTIFY_ID, "sendNotifications", allow_duplicate=True),
        Input(PUBLISH_VIEW_CONFIRM_ID, "n_clicks"),
        State(ids.STATE_VIEW_ID, "data"),
        State(constants.STATE_EXPERIMENT_ID, "data"),
        prevent_initial_call=True,
        running=busy_while_running(PUBLISH_VIEW_CONFIRM_ID),
    )
    def publish_view(
        n_clicks: int | None, view_id: models.ViewId | None, experiment_id: models.ExperimentId
    ) -> tuple[bool, list[dict[str, Any]]]:
        if not n_clicks or view_id is None:
            raise PreventUpdate
        store = get_data_store()
        # Offered only to a view's owner who is an editor, as the page was drawn: either may have changed since.
        # A view that has gone loads as the shared page, which nobody owns.
        view = page_repository.load_page(store, page_repository.ExperimentRef(experiment_id, view_id))
        if view.owner_id != get_current_user().id:
            return False, notice("Shared view not changed", "This view is gone, or no longer yours.")
        try:
            page_repository.make_shared(store, experiment_id, view)
        except PermissionError:
            return False, notice("Shared view not changed", "Only an editor of the project can change it.")
        return False, notice(
            "Shared view changed",
            f"Everyone who opens this experiment now sees what “{view.name}” shows.",
            color=NoticeColor.GREEN,
        )


def _register_export_import(app: Dash) -> None:
    @app.callback(
        Output(EXPORT_VIEW_MODAL_ID, "opened"),
        Output(EXPORT_VIEW_BODY_ID, "children"),
        Input(EXPORT_VIEW_OPEN_ID, "n_clicks"),
        State(ids.STATE_PAGE_STORAGE, "data"),
        State(VIEW_SELECT_ID, "data"),
        State(VIEW_SELECT_ID, "value"),
        prevent_initial_call=True,
    )
    def export_view(
        n_clicks: int | None, page_json: str, options: list[dict[str, str]], value: str
    ) -> tuple[bool, Component]:
        if not n_clicks:
            raise PreventUpdate
        page = page_model.BasicExperimentPage.model_validate_json(page_json)
        name = _label_of(options, value, "Shared view")
        exported = ViewFile.of(page, name=name).model_dump_json(indent=2)
        return True, html.Div(
            [
                dmc.Code(exported, block=True, className="dl-snippet", mah=420, style={"overflow": "auto"}),
                dmc.CopyButton(
                    value=exported,
                    children=[icon(Icon.COPY), " Copy"],
                    copiedChildren=[icon(Icon.COPIED), " Copied"],
                    color="gray",
                    copiedColor="green",
                    variant="subtle",
                    size="compact-xs",
                    className="dl-snippet-copy",
                ),
            ],
            style={"position": "relative"},
        )

    @app.callback(
        Output(VIEW_SELECT_ID, "data", allow_duplicate=True),
        Output(VIEW_SELECT_ID, "value", allow_duplicate=True),
        Output(IMPORT_VIEW_MODAL_ID, "opened", allow_duplicate=True),
        Output(IMPORT_VIEW_JSON_ID, "error"),
        Input(IMPORT_VIEW_CONFIRM_ID, "n_clicks"),
        State(IMPORT_VIEW_JSON_ID, "value"),
        State(constants.STATE_EXPERIMENT_ID, "data"),
        prevent_initial_call=True,
    )
    def import_view(
        n_clicks: int | None, raw: str | None, experiment_id: models.ExperimentId
    ) -> tuple[Any, ...]:
        if not n_clicks:
            raise PreventUpdate
        try:
            view = ViewFile.model_validate_json(raw or "")
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(part) for part in first["loc"]) or "file"
            return no_update, no_update, no_update, f"Not a dlboard view ({where}: {first['msg']})"
        store = get_data_store()
        created = _create_view(store, experiment_id, view)
        return _options(store, experiment_id), str(created.id), False, None


class _SyncedView(NamedTuple):
    """The header caught up with the view on screen: each field is an output of `sync_view_after_edit`, in its order."""

    options: list[dict[str, str]]
    selected: str
    view_id: models.ViewId | None
    suppress_navigation: bool
    menu_class: str
    fork_hint_style: dict[str, str]
    share_switch_style: dict[str, str]
    shared: bool
    forked_opened: bool | NoUpdate = no_update
    forked_text: str | NoUpdate = no_update
    forked: dict[str, Any] | NoUpdate = no_update
    duplicated: bool = False


def _register_sync_after_edit(app: Dash) -> None:
    app.clientside_callback(
        _GATE_VIEW_SYNC_JS.source,
        Output(VIEW_SYNC_REQUEST_ID, "data"),
        Input(ids.STATE_PAGE_STORAGE, "data"),
        prevent_initial_call=True,
    )

    @app.callback(
        Output(VIEW_SELECT_ID, "data", allow_duplicate=True),
        Output(VIEW_SELECT_ID, "value", allow_duplicate=True),
        Output(ids.STATE_VIEW_ID, "data", allow_duplicate=True),
        Output(VIEW_NAV_SUPPRESS_ID, "data", allow_duplicate=True),
        Output(VIEW_MENU_ID, "className"),
        Output(VIEW_FORK_HINT_ID, "style"),
        Output(SHARE_VIEW_SWITCH_WRAP_ID, "style"),
        Output(SHARE_VIEW_SWITCH_ID, "checked"),
        Output(VIEW_FORKED_MODAL_ID, "opened"),
        Output(VIEW_FORKED_TEXT_ID, "children"),
        Output(VIEW_FORKED_ID, "data"),
        Output(VIEW_DUPLICATED_ID, "data", allow_duplicate=True),
        Input(VIEW_SYNC_REQUEST_ID, "data"),
        State(ids.STATE_VIEW_ID, "data"),
        State(constants.STATE_EXPERIMENT_ID, "data"),
        State(VIEW_DUPLICATED_ID, "data"),
        prevent_initial_call=True,
    )
    def sync_view_after_edit(
        page_json: str,
        current_view_id: models.ViewId | None,
        experiment_id: models.ExperimentId,
        duplicated: bool,  # noqa: FBT001
    ) -> _SyncedView:
        """
        Keep the picker and `STATE_VIEW_ID` in step with whichever page an edit actually landed in.

        Every persisting callback on this page writes its result to `STATE_PAGE_STORAGE` -- this is
        the one place that reacts to *any* of them, so an edit that branched into a new personal
        view (`_page_repository.save_page`) shows up here without every one of those callbacks
        needing to know views exist at all. Cheap on the (overwhelmingly common) no-branch tick: the
        comparison below is pure Python, so the `list_views` read only happens on an actual branch.

        Arms `VIEW_NAV_SUPPRESS_ID` alongside its own `VIEW_SELECT_ID.value` write -- see that id's
        own docstring for why the picker's navigate-on-select callback needs it. Also reveals the
        menu's rename/delete items and the Private/Shared switch, and hides the "edits save to a copy"
        badge, since the page on screen is now yours -- and asks whether to keep it (`VIEW_FORKED_MODAL_ID`), because a
        branch is otherwise silent: it's the edit you were making that created a view, something as
        small as hiding a run, and a view kept that you never meant to make is clutter (#735). Not for
        "Duplicate this view" (`VIEW_DUPLICATED_ID`), where you named the new view yourself.

        The switch is set to the page too, same reasoning: a branch always creates a brand-new,
        private view (see `save_page`), so it may no longer say what it said of the page you branched
        *from* (if that one happened to be shared).
        """
        page = page_model.BasicExperimentPage.model_validate_json(page_json)
        effective = page.id if page.owner_id is not None else None
        if effective == current_view_id:
            raise PreventUpdate
        store = get_data_store()
        is_owner = page.owner_id == get_current_user().id
        synced = _SyncedView(
            options=_options(store, experiment_id),
            selected=str(effective) if effective is not None else SHARED_VIEW,
            view_id=effective,
            suppress_navigation=True,
            menu_class=_menu_class(is_owner=is_owner),
            fork_hint_style=_fork_hint_style(is_owner=is_owner),
            share_switch_style=_share_switch_style(is_owner=is_owner),
            shared=page.shared,
        )
        if is_owner and effective is not None and not duplicated:
            previous = (
                None
                if current_view_id is None
                else store.get_view(page_model.BasicExperimentPage, current_view_id)
            )
            original = f"“{previous.name}”" if previous is not None else "The shared view"
            said = (
                f"{original} isn't yours, so your change went into a new view of your own, “{page.name}”. "
                f"{original} is unchanged. Keep your view (rename it from the ⋯ menu), or undo the change "
                "and go back."
            )
            forked = Forked(view_id=effective, source_view_id=current_view_id)
            return synced._replace(forked_opened=True, forked_text=said, forked=forked.model_dump())
        return synced

    @app.callback(
        Output(VIEW_FORKED_MODAL_ID, "opened", allow_duplicate=True),
        Input(VIEW_FORK_KEEP_ID, "n_clicks"),
        prevent_initial_call=True,
    )
    def keep_fork(n_clicks: int | None) -> bool:
        if not n_clicks:
            raise PreventUpdate
        return False

    @app.callback(
        Output(VIEW_FORKED_MODAL_ID, "opened", allow_duplicate=True),
        Output(VIEW_SELECT_ID, "data", allow_duplicate=True),
        Output(VIEW_SELECT_ID, "value", allow_duplicate=True),
        Input(VIEW_FORK_UNDO_ID, "n_clicks"),
        State(VIEW_FORKED_ID, "data"),
        State(constants.STATE_EXPERIMENT_ID, "data"),
        prevent_initial_call=True,
    )
    def undo_fork(
        n_clicks: int | None, forked: dict[str, Any] | None, experiment_id: models.ExperimentId
    ) -> tuple[Any, ...]:
        """
        Delete the view the edit made, and go back to the one it was made from, as picking it would.

        The picker navigates (`view_navigate.js`), not this: a callback that writes the page's `Location` is one more
        request every load of the page makes (`page_load_budget_test.py`).
        """
        if not n_clicks or forked is None:
            raise PreventUpdate
        branch = Forked.model_validate(forked)
        store = get_data_store()
        store.delete_view(branch.view_id, get_current_user().id)
        source = (
            None
            if branch.source_view_id is None
            else store.get_view(page_model.BasicExperimentPage, branch.source_view_id)
        )
        options = _options(
            store, experiment_id, foreign_view=None if source is None else (source.id, source.name)
        )
        return False, options, SHARED_VIEW if source is None else str(source.id)

    # The above changing `STATE_VIEW_ID` (without a page reload) still needs the address bar to
    # catch up, so a bookmark or a refresh keeps landing on the same branch -- purely client-side.
    app.clientside_callback(
        _SYNC_VIEW_URL_JS.source,
        Output(ids.STATE_VIEW_ID, "data", allow_duplicate=True),
        Input(ids.STATE_VIEW_ID, "data"),
        prevent_initial_call=True,
    )


def _register_delete(app: Dash) -> None:
    def _delete_view(view_id: models.ViewId) -> str:
        store = get_data_store()
        view = store.get_view(page_model.BasicExperimentPage, view_id)
        store.delete_view(view_id, get_current_user().id)
        return relative_path(f"/experiment/{view.experiment_id}" if view is not None else "/")

    register_delete_callbacks(app, DELETE_VIEW_IDS, State(ids.STATE_VIEW_ID, "data"), on_confirm=_delete_view)


def register_view_callbacks(app: Dash) -> None:
    """Wire the view picker: switching views, and duplicating/renaming/sharing/publishing/exporting/importing/deleting them."""
    _register_switching(app)
    _register_duplicate(app)
    _register_rename(app)
    _register_share_toggle(app)
    _register_publish(app)
    _register_export_import(app)
    _register_sync_after_edit(app)
    _register_delete(app)
