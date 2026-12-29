"""
An experiment's notes: a thread of comments in a side drawer, each optionally about runs or people.

Costs one count query per page load and nothing more until opened: the thread and the run/people
pickers load when the drawer opens. It stays current without a polling loop of its own -- posting
or deleting a note bumps `Experiment.notes_revision`, which the experiment page's existing live
poll already reads (see `poll_for_updates`) and hands to `STATE_NOTES_REVISION` only when it
changed.
"""

from __future__ import annotations

import typing
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, cast

import dash_mantine_components as dmc
import pendulum
from dash import ALL, Input, NoUpdate, Output, State, ctx, html, no_update
from dash.dcc import Store
from dash.exceptions import PreventUpdate

from dlboard import models
from dlboard.serve import ClientsideScript, Icon, get_current_user, get_data_store, icon, series_swatch_class
from dlboard.serve import _constants as constants
from dlboard.serve._component_ids import ButtonId, DivId, ModalId, StoreId, ValueId
from dlboard.serve._pages._dash_helpers import (
    TriggeredId,
    busy_while_running,
    require_triggered_id,
    tooltipped_action_icon,
)
from dlboard.serve._pages._dataframe_helpers import run_display_name
from dlboard.serve._pages._delete_confirm import DeleteConfirmIds, delete_confirm_modal
from dlboard.serve._pages._experiment._run_picker import register_run_search, run_options

if TYPE_CHECKING:
    from collections.abc import Iterable

    from dash import Dash
    from dash.development.base_component import Component

    from dlboard.models import DataStore
    from dlboard.serve._pages._experiment import _ids as ids

STATE_NOTES_REVISION: StoreId[ids.ExperimentPage] = StoreId("notes-revision-state")
"""The `Experiment.notes_revision` this page last showed; the live poll updates it on a change."""

NOTES_OPEN_ID: ButtonId[ids.ExperimentPage] = ButtonId("notes-open")
NOTES_COUNT_ID: DivId[ids.ExperimentPage] = DivId("notes-count")
NOTES_DRAWER_ID: ModalId[ids.ExperimentPage] = ModalId("notes-drawer")
NOTES_THREAD_ID: DivId[ids.ExperimentPage] = DivId("notes-thread")
NOTES_BODY_ID: ValueId[ids.ExperimentPage] = ValueId("notes-body")
NOTES_RUNS_ID: ValueId[ids.ExperimentPage] = ValueId("notes-runs")
NOTES_MENTIONS_ID: ValueId[ids.ExperimentPage] = ValueId("notes-mentions")
NOTES_POST_ID: ButtonId[ids.ExperimentPage] = ButtonId("notes-post")
MENTION_LIMIT: typing.Final = 50
"""The most people the mention picker lists at once: the first by name, or the ones its search finds."""
_DELETE_NOTE_TYPE: typing.Final = "delete-note"
_DELETE_NOTE_MODAL: ModalId[ids.ExperimentPage] = ModalId("notes-delete-modal")
_DELETE_NOTE_CONFIRM: ButtonId[ids.ExperimentPage] = ButtonId("notes-delete-confirm")
_DELETE_NOTE_CANCEL: ButtonId[ids.ExperimentPage] = ButtonId("notes-delete-cancel")
_DELETE_NOTE = DeleteConfirmIds(
    button=_DELETE_NOTE_TYPE,  # the type of each note's own button, which are pattern-matched
    modal=_DELETE_NOTE_MODAL,
    confirm=_DELETE_NOTE_CONFIRM,
    cancel=_DELETE_NOTE_CANCEL,
)
_DELETING_NOTE: StoreId[ids.ExperimentPage] = StoreId("notes-deleting")
"""The note a delete button was clicked for, until its confirmation is answered."""


class _NoteButton(TriggeredId):
    note: int


_OPEN_ON_CLICK_JS = ClientsideScript(Path(__file__).with_name("open_on_click.js"))


def notes_button(count: int) -> dmc.Button:
    """The header's "Notes" button, with how many there are."""
    return dmc.Button(
        "Notes",
        id=NOTES_OPEN_ID,
        leftSection=icon(Icon.NOTES),
        rightSection=dmc.Badge(str(count), id=NOTES_COUNT_ID, size="xs", variant="light", circle=True),
        variant="subtle",
        color="gray",
        size="xs",
    )


def notes_drawer() -> dmc.Drawer:
    """The thread and its composer; filled in when opened."""
    return dmc.Drawer(
        id=NOTES_DRAWER_ID,
        title="Notes",
        position="right",
        size="md",
        opened=False,
        children=dmc.Stack(
            [
                html.Div(id=NOTES_THREAD_ID),
                dmc.Divider(),
                dmc.Textarea(
                    id=NOTES_BODY_ID,
                    placeholder="Write a note…",
                    autosize=True,
                    minRows=3,
                    **cast("dict[str, Any]", {"aria-label": "Note"}),
                ),
                dmc.MultiSelect(
                    id=NOTES_RUNS_ID,
                    placeholder="About runs…",
                    data=[],
                    value=[],
                    searchable=True,
                    size="xs",
                    comboboxProps={"withinPortal": False},
                ),
                dmc.MultiSelect(
                    id=NOTES_MENTIONS_ID,
                    placeholder="Mention people…",
                    data=[],
                    value=[],
                    searchable=True,
                    size="xs",
                    comboboxProps={"withinPortal": False},
                ),
                dmc.Group(
                    dmc.Button("Post", id=NOTES_POST_ID, leftSection=icon(Icon.NOTES)), justify="flex-end"
                ),
                delete_confirm_modal(_DELETE_NOTE, entity_noun="note", body="It is deleted for good."),
                Store(id=_DELETING_NOTE),
            ]
        ),
    )


def _note(
    comment: models.Comment,
    users: dict[models.UserId, models.User],
    runs: dict[models.RunId, models.Run],
    me: models.User,
) -> Component:
    author = users[comment.author_id].username if comment.author_id in users else "unknown"
    chips = [
        *(
            dmc.Badge(
                run_display_name(runs[run_id]),
                variant="default",
                leftSection=html.Span(className=series_swatch_class(run_id)),
                tt="none",
            )
            for run_id in comment.run_ids
            if run_id in runs
        ),
        *(
            dmc.Badge(f"@{users[user_id].username}", variant="light", tt="none")
            for user_id in comment.mentioned_user_ids
            if user_id in users
        ),
    ]
    written = pendulum.instance(comment.created_at).diff_for_humans(pendulum.now("UTC"), absolute=True)
    return dmc.Paper(
        [
            dmc.Group(
                [
                    dmc.Avatar(name=author, color="initials", size="sm", radius="xl"),
                    dmc.Text(author, size="sm", fw=600),
                    dmc.Text(f"{written} ago", size="xs", c="dimmed", style={"flex": 1}),
                    tooltipped_action_icon(
                        Icon.DELETE,
                        component_id={"type": _DELETE_NOTE_TYPE, "note": comment.id},
                        label="Delete this note",
                        color="red",
                        size="xs",
                    )
                    if comment.author_id == me.id
                    else None,
                ],
                gap="xs",
                wrap="nowrap",
            ),
            dmc.Text(comment.body, size="sm", mt=6, style={"whiteSpace": "pre-wrap"}),
            dmc.Group(chips, gap=4, mt=6) if chips else None,
        ],
        withBorder=True,
        p="sm",
    )


def _mention_options(
    store: DataStore[...], *, search: str = "", keep: Iterable[str] = ()
) -> list[dict[str, str]]:
    """The people a note can mention: those it has picked (`keep`, as values) and the first `MENTION_LIMIT` `search` finds."""
    found = store.get_users(name_contains=search, limit=MENTION_LIMIT)
    kept = frozenset(models.UserId(int(value)) for value in keep) - {user.id for user in found}
    picked = store.get_users(kept) if kept else list[models.User]()
    return [{"value": str(user.id), "label": user.username} for user in [*picked, *found]]


def _thread(store: DataStore[...], experiment_id: models.ExperimentId) -> tuple[Component, int]:
    """The rendered thread and how many notes it has."""
    comments = store.list_comments(experiment_id)
    # Only the runs and people the notes are about: an experiment's runs (and a site's users) are unbounded, its notes' are
    # what they name.
    about = frozenset(run_id for comment in comments for run_id in comment.run_ids)
    runs = list(store.get_runs(experiment_id, limit=None, run_ids=about)) if about else list[models.Run]()
    named = frozenset(
        user_id for comment in comments for user_id in (comment.author_id, *comment.mentioned_user_ids)
    )
    me = get_current_user()
    users_by_id, runs_by_id = {u.id: u for u in store.get_users(named)}, {r.id: r for r in runs}
    thread = (
        dmc.Stack([_note(c, users_by_id, runs_by_id, me) for c in comments], gap="xs")
        if comments
        else dmc.Text("No notes yet. Start the thread below.", size="sm", c="dimmed")
    )
    return thread, len(comments)


class _Posted(NamedTuple):
    """What `post_note` writes, in the order of its outputs: whatever it leaves out stays as it was."""

    thread: Component | NoUpdate = no_update
    count: str | NoUpdate = no_update
    body: str | NoUpdate = no_update
    error: str | None = None
    run_ids: list[str] | NoUpdate = no_update
    user_ids: list[str] | NoUpdate = no_update


def register_notes_callbacks(app: Dash) -> None:
    """Wire the notes drawer: open, load/refresh, post, delete."""
    register_run_search(app, NOTES_RUNS_ID)
    app.clientside_callback(
        _OPEN_ON_CLICK_JS.source,
        Output(NOTES_DRAWER_ID, "opened"),
        Input(NOTES_OPEN_ID, "n_clicks"),
        prevent_initial_call=True,
    )

    @app.callback(
        Output(NOTES_THREAD_ID, "children"),
        Output(NOTES_COUNT_ID, "children"),
        Output(NOTES_RUNS_ID, "data", allow_duplicate=True),
        Output(NOTES_MENTIONS_ID, "data"),
        Input(NOTES_DRAWER_ID, "opened"),
        Input(STATE_NOTES_REVISION, "data"),
        State(constants.STATE_EXPERIMENT_ID, "data"),
        prevent_initial_call=True,
    )
    def load_notes(
        opened: bool,  # noqa: FBT001
        _revision: int | None,
        experiment_id: models.ExperimentId,
    ) -> tuple[Any, ...]:
        if ctx.triggered_id == NOTES_DRAWER_ID and not opened:
            raise PreventUpdate
        store = get_data_store()
        if not opened:
            # A note came or went while the drawer's closed: just keep the button's count honest.
            return no_update, str(len(store.list_comments(experiment_id))), no_update, no_update
        thread, count = _thread(store, experiment_id)
        return thread, str(count), run_options(store, experiment_id), _mention_options(store)

    @app.callback(
        Output(NOTES_MENTIONS_ID, "data", allow_duplicate=True),
        Input(NOTES_MENTIONS_ID, "searchValue"),
        State(NOTES_MENTIONS_ID, "value"),
        prevent_initial_call=True,
    )
    def search_people(search: str | None, picked: list[str] | None) -> list[dict[str, str]]:
        return _mention_options(get_data_store(), search=search or "", keep=picked or ())

    @app.callback(
        Output(NOTES_THREAD_ID, "children", allow_duplicate=True),
        Output(NOTES_COUNT_ID, "children", allow_duplicate=True),
        Output(NOTES_BODY_ID, "value"),
        Output(NOTES_BODY_ID, "error"),
        Output(NOTES_RUNS_ID, "value"),
        Output(NOTES_MENTIONS_ID, "value"),
        Input(NOTES_POST_ID, "n_clicks"),
        State(NOTES_BODY_ID, "value"),
        State(NOTES_RUNS_ID, "value"),
        State(NOTES_MENTIONS_ID, "value"),
        State(constants.STATE_EXPERIMENT_ID, "data"),
        running=busy_while_running(NOTES_POST_ID),  # one note a click, however fast the clicks
        prevent_initial_call=True,
    )
    def post_note(
        n_clicks: int | None,
        body: str | None,
        run_ids: list[str],
        user_ids: list[str],
        experiment_id: models.ExperimentId,
    ) -> _Posted:
        if not n_clicks:
            raise PreventUpdate
        if not body or not body.strip():
            return _Posted(error="Write something first")
        store = get_data_store()
        store.add_comment(
            models.NewComment(
                experiment_id=experiment_id,
                author_id=get_current_user().id,
                body=body.strip(),
                run_ids=[models.RunId(int(r)) for r in run_ids or []],
                mentioned_user_ids=[models.UserId(int(u)) for u in user_ids or []],
            )
        )
        thread, count = _thread(store, experiment_id)
        return _Posted(thread=thread, count=str(count), body="", run_ids=[], user_ids=[])

    _register_note_deletion(app)


def _register_note_deletion(app: Dash) -> None:
    """A note's delete button asks first; only the confirmation deletes it, and draws the thread again."""

    @app.callback(
        Output(_DELETE_NOTE.modal, "opened", allow_duplicate=True),
        Output(_DELETING_NOTE, "data"),
        Input({"type": _DELETE_NOTE_TYPE, "note": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def ask_to_delete_note(clicks: list[int | None]) -> tuple[bool, int]:
        if not any(clicks):  # the thread drawn again (a note posted or deleted), not a click
            raise PreventUpdate
        return True, require_triggered_id(_NoteButton).note

    @app.callback(
        Output(_DELETE_NOTE.modal, "opened", allow_duplicate=True),
        Input(_DELETE_NOTE.cancel, "n_clicks"),
        prevent_initial_call=True,
    )
    def cancel_delete_note(n_clicks: int | None) -> bool:
        if not n_clicks:
            raise PreventUpdate
        return False

    @app.callback(
        Output(NOTES_THREAD_ID, "children", allow_duplicate=True),
        Output(NOTES_COUNT_ID, "children", allow_duplicate=True),
        Output(_DELETE_NOTE.modal, "opened", allow_duplicate=True),
        Input(_DELETE_NOTE_CONFIRM, "n_clicks"),
        State(_DELETING_NOTE, "data"),
        State(constants.STATE_EXPERIMENT_ID, "data"),
        running=busy_while_running(_DELETE_NOTE_CONFIRM),
        prevent_initial_call=True,
    )
    def delete_note(
        n_clicks: int | None, note_id: int | None, experiment_id: models.ExperimentId
    ) -> tuple[Any, str, bool]:
        if not n_clicks or note_id is None:
            raise PreventUpdate
        store = get_data_store()
        store.delete_comment(note_id, get_current_user().id)
        thread, count = _thread(store, experiment_id)
        return thread, str(count), False
