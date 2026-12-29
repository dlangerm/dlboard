"""
Marking runs from a run list: Keep and Release, and a Tags menu to add or remove one; the lock and the Tags column patched in place.

Keeping takes a run out of retention's reach, so it is an editor's; releasing it, an owner's. A tag is the project's, shared by
everyone in it, so putting one on or taking one off is an editor's (`AuthorizingDataStore`). The answer is the runs' rows with
their marks as they are now (`_rows.RowUpdates`), as pinning's is, so that it never draws the list again.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any, cast

import dash_mantine_components as dmc

from dlboard.serve import Icon, get_current_user, get_data_store
from dlboard.serve._pages._dash_helpers import NoticeColor, notice
from dlboard.serve._pages._run_list._bar import TAG_PICKER_LIMIT, menu_action, menu_button, simple_action
from dlboard.serve._pages._run_list._columns import KEPT_FIELD, TAGS_FIELD
from dlboard.serve._pages._run_list._ids import tag_picker
from dlboard.serve._pages._run_list._model import RunAction
from dlboard.serve._pages._run_list._rows import Patched, RowUpdate, RowUpdates

if TYPE_CHECKING:
    from collections.abc import Callable

    from dash.development.base_component import Component

    from dlboard.models import DataStore, ProjectId, RunId
    from dlboard.serve._pages._run_list._ids import RunListSurface
    from dlboard.serve._pages._run_list._model import RunActionRequest


def mark_runs(request: RunActionRequest, grid: str) -> Patched:
    """Keep, release, tag or untag the requested runs as the viewer; refused (with a notice) if their role does not allow it."""
    store, me = get_data_store(), get_current_user()
    count = len(request.run_ids)
    runs = f"{count} run{'s' if count != 1 else ''}"
    tag = frozenset({request.tag} if request.tag is not None else ())
    act: Callable[[], None]
    values: Callable[[], dict[RunId, dict[str, Any]]]
    match request.action:
        case RunAction.KEEP | RunAction.RELEASE:
            kept = request.action is RunAction.KEEP
            act = partial(store.keep_runs if kept else store.release_runs, request.run_ids, me)
            done = (
                (f"Kept {runs}", "Retention never deletes a kept run.")
                if kept
                else (f"Released {runs}", "Retention may delete them again.")
            )
            refused = (
                "Keeping a run is an editor's to do."
                if kept
                else "Only an owner of the project releases a kept run."
            )

            def values() -> dict[RunId, dict[str, Any]]:
                return {run: {KEPT_FIELD: kept} for run in request.run_ids}

        case RunAction.TAG | RunAction.UNTAG:
            if request.action is RunAction.TAG:
                act = partial(store.tag_runs, request.run_ids, tag, me)
                done = (f"Tagged {runs} {request.tag!r}", "Shared with everyone in the project.")
            else:
                act = partial(store.untag_runs, request.run_ids, tag)
                done = (f"Took {request.tag!r} off {runs}", "Shared with everyone in the project.")
            refused = "Tagging a run is an editor's to do."

            def values() -> dict[RunId, dict[str, Any]]:
                tags = store.run_tags(request.run_ids)
                return {run: {TAGS_FIELD: tags.get(run, [])} for run in request.run_ids}

        case (
            RunAction.DRAW
            | RunAction.HIDE
            | RunAction.DIFF
            | RunAction.DELETE
            | RunAction.PIN
            | RunAction.UNPIN
            | RunAction.REMOVE
            | RunAction.COMPARE_NEW
            | RunAction.COMPARE_ADD
            | RunAction.COMPARE_PINS
        ):
            msg = f"{request.action} is not marking a run"
            raise ValueError(msg)
    try:
        act()
    except PermissionError:
        return Patched(None, notice("Not yours to change", refused, color=NoticeColor.RED))
    rows = RowUpdates(
        grid=grid, rows=[RowUpdate(run_id=run, values=v) for run, v in sorted(values().items())]
    )
    return Patched(rows.dump(), notice(*done, color=NoticeColor.GRAY))


def keep_items(surface: RunListSurface) -> list[Component]:
    """Keep and Release, for the "more" menu of `surface`'s bar."""
    return [
        menu_action(surface, RunAction.KEEP, "Keep", icon_name=Icon.KEPT),
        menu_action(surface, RunAction.RELEASE, "Release", icon_name=Icon.RELEASED),
    ]


def tag_menu(surface: RunListSurface, store: DataStore[...], project_id: ProjectId) -> Component:
    """
    The bar's Tags menu for `surface`'s list: a tag box, with Add and Remove to put what is typed on the selected runs or off.

    The box offers the project's first tags, and searches the rest on the server as someone types (`register_run_list`). A
    popover rather than a menu, which would take the keys typed in the box for its own; the box's options are drawn inside it,
    so picking one is not a click outside that closes it, and Add and Remove sit beside the box, where its options never cover
    them.
    """
    return dmc.Popover(
        [
            dmc.PopoverTarget(menu_button("Tags")),
            dmc.PopoverDropdown(
                dmc.Stack(
                    [
                        dmc.Group(
                            [
                                dmc.Autocomplete(
                                    id=tag_picker(surface).of(project_id),
                                    data=store.search_tags(project_id, limit=TAG_PICKER_LIMIT),
                                    limit=TAG_PICKER_LIMIT,
                                    placeholder="Tag name",
                                    size="xs",
                                    flex=1,
                                    comboboxProps={"withinPortal": False},
                                    # The bar is drawn again whenever the list changes under it (someone else tagged a run):
                                    # what is typed stays.
                                    persistence=True,
                                    persistence_type="memory",
                                    **cast(
                                        "dict[str, Any]", {"data-autofocus": True, "aria-label": "Tag name"}
                                    ),
                                ),
                                simple_action(surface, RunAction.TAG, "Add", icon_name=Icon.ADD),
                                simple_action(surface, RunAction.UNTAG, "Remove", icon_name=Icon.CLOSE),
                            ],
                            gap=4,
                            wrap="nowrap",
                        ),
                        dmc.Text("Tags are shared with everyone in the project.", size="xs", c="dimmed"),
                    ],
                    gap="xs",
                ),
            ),
        ],
        position="bottom-start",
        width=320,
        trapFocus=True,
        withinPortal=True,
        shadow="md",
    )
