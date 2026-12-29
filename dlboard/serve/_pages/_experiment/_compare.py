"""
Starting a comparison from runs, wherever they are listed: the menus that offer it, and what they do.

From any run list (an experiment's, a project's pinned runs, another comparison's) the selected runs can start a comparison or
be added to one, and every run of the project pinned in a colour can be compared in one step. Each ends on the comparison
itself, so what comes after pinning some runs is looking at them together.
"""

from __future__ import annotations

import typing
from typing import TYPE_CHECKING, Any

import dash_mantine_components as dmc
from dash import html

from dlboard import models
from dlboard.models import PinColor
from dlboard.serve import Icon, get_current_user, get_data_store, icon
from dlboard.serve._backend._comparison_settings import ComparisonSettings
from dlboard.serve._pages import _run_list
from dlboard.serve._pages._dash_helpers import NoticeColor, notice
from dlboard.serve._pages._experiment import _page_model as page_model
from dlboard.serve._pages._experiment._page_repository import unique_comparison_name
from dlboard.serve._pages._pins._pin_view import pin_glyph
from dlboard.serve._pages._run_list._ids import action_button
from dlboard.serve._url import relative_path

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from dash.development.base_component import Component

    from dlboard.models import ComparisonSummary, DataStore

OFFERED_COMPARISONS: typing.Final = 10
"""How many comparisons the menu offers to add runs to: the first few, the rest being a click on the project page away."""


def addable_comparisons(store: DataStore[...], project_id: models.ProjectId) -> list[ComparisonSummary]:
    """
    The comparisons `compare_menu` offers to add runs to: the first of those whose runs the viewer may change.

    One more than it offers, so that leaving out the one on screen still leaves it as many.
    """
    return store.search_comparisons(
        project_id,
        get_current_user().id,
        which=models.ComparisonFilter.EDITABLE,
        limit=OFFERED_COMPARISONS + 1,
    ).comparisons


def compare_menu(
    surface: _run_list.RunListSurface,
    addable: Sequence[ComparisonSummary],
    *,
    current: int | None = None,
    here: bool = False,
    diff: bool = False,
) -> Component:
    """
    A menu that starts a comparison of the selected runs, or adds them to one of `addable` (not `current`, the one on screen).

    `here` (the page is an editable comparison) makes the first item add to `current` rather than start a new one: a view is
    not forked by a change to the runs it draws. Offers a bounded few of the others: a project can have as many comparisons
    as its people make. `diff` (the page has the A/B modal) offers that first: both are ways to look at runs together.
    """
    buttons = action_button(surface)
    others = [c for c in addable if c.id != current][:OFFERED_COMPARISONS]
    return dmc.Menu(
        [
            dmc.MenuTarget(_run_list.menu_button("Compare")),
            dmc.MenuDropdown(
                [
                    *(
                        [
                            _run_list.menu_action(
                                surface, _run_list.RunAction.DIFF, "Diff side by side", icon_name=Icon.COMPARE
                            ),
                            dmc.MenuDivider(),
                        ]
                        if diff
                        else []
                    ),
                    dmc.MenuItem(
                        "Add to this comparison" if here else "New comparison",
                        id=buttons.of(_run_list.RunAction.COMPARE_NEW),
                        leftSection=icon(Icon.ADD),
                    ),
                    *(
                        [
                            dmc.MenuDivider(),
                            dmc.MenuLabel("Add to"),
                            *(
                                dmc.MenuItem(
                                    c.name
                                    + ("" if c.owner_id == get_current_user().id else f" · {c.owner_name}"),
                                    id=buttons.of(_run_list.RunAction.COMPARE_ADD, comparison_id=c.id),
                                )
                                for c in others
                            ),
                        ]
                        if others
                        else []
                    ),
                ]
            ),
        ],
        position="bottom-start",
        withinPortal=True,
    )


def pins_menu(
    surface: _run_list.RunListSurface,
    counts: Mapping[PinColor, int],
    chips: Component | None,
    *,
    here: bool = False,
) -> Component | None:
    """
    A list's Pins menu, in its header: the `chips` that show only its runs pinned in some colours, and the colours to compare.

    Each colour to compare is a pin, with how many runs of the project it holds: a click compares them all, whoever pinned
    them, or adds them to the comparison on screen (`here`). Neither needs a run selected. The menu's button is marked while a
    chip is picked (`dl-pins-menu`'s style), as the list is then filtered by it. `None` when nothing is pinned.
    """
    if not counts and chips is None:
        return None
    buttons = action_button(surface)
    return html.Div(
        dmc.Menu(
            [
                dmc.MenuTarget(
                    dmc.Button(
                        "Pins",
                        variant="subtle",
                        color="gray",
                        size="compact-xs",
                        leftSection=icon(Icon.PIN),
                        rightSection=icon(Icon.CHEVRON_DOWN),
                        className="dl-pins-target",
                    )
                ),
                dmc.MenuDropdown(
                    [
                        *(
                            [dmc.MenuLabel("Show only"), html.Div(chips, className="dl-pins-filter")]
                            if chips is not None
                            else []
                        ),
                        *([dmc.MenuDivider()] if chips is not None and counts else []),
                        *(
                            [dmc.MenuLabel("Add to this comparison" if here else "Compare all pinned")]
                            if counts
                            else []
                        ),
                        *(
                            dmc.MenuItem(
                                dmc.Group(
                                    [pin_glyph(color), dmc.Text(str(counts[color]), size="sm")], gap="xs"
                                ),
                                id=buttons.of(_run_list.RunAction.COMPARE_PINS, color=color),
                                **typing.cast(
                                    "dict[str, Any]",
                                    {
                                        "aria-label": f"{'Add' if here else 'Compare'} {color.value} pins"
                                        + (" to this comparison" if here else "")
                                    },
                                ),
                            )
                            for color in PinColor
                            if color in counts
                        ),
                    ]
                ),
            ],
            position="bottom-end",
            # In the header's own tree, not a portal, so the button can be marked by the chips picked in it; fixed, so the
            # sidebar's scrolling does not cut it off. Kept mounted, so the chips filter the list with it closed.
            withinPortal=False,
            floatingStrategy="fixed",
            keepMounted=True,
        ),
        className="dl-pins-menu",
    )


class Compared(typing.NamedTuple):
    """What an action to compare did: where to go to see it, if anywhere, and a notice if it has one to give."""

    destination: str | None
    notice: list[dict[str, Any]] | None
    changed: bool = False
    """Whether the runs of the comparison on screen changed, so its list is drawn again (`here`, no navigation)."""


def _add_here(run_ids: Collection[models.RunId], comparison_id: models.ViewId) -> Compared:
    """Add `run_ids` to the comparison on screen, which stays where it is."""
    try:
        added = get_data_store().add_comparison_runs(
            comparison_id, frozenset(run_ids), added_by=get_current_user().id
        )
    except PermissionError:
        return Compared(
            None,
            notice(
                "Not yours to change",
                "Only its owner, or an editor of a shared comparison, can add runs to it.",
                color=NoticeColor.RED,
            ),
        )
    except ValueError as refused:
        return Compared(None, notice("Not added", str(refused), color=NoticeColor.RED))
    if not added:
        return Compared(
            None, notice("Nothing new", "Those runs are already in it.", color=NoticeColor.YELLOW)
        )
    message = f"Added {added} run{'s' if added != 1 else ''}."
    return Compared(None, notice("Runs added", message, color=NoticeColor.GREEN), changed=True)


def _own_comparison_of(
    store: DataStore[...], project_id: models.ProjectId, me: models.UserId, run_ids: frozenset[models.RunId]
) -> int | None:
    """The id of a comparison of the viewer's in the project with exactly `run_ids` as its runs, if there is one."""
    for summary in store.list_comparisons(project_id, me):
        if summary.owner_id != me or summary.run_count != len(run_ids):
            continue
        if frozenset(run.id for run in store.comparison_runs(summary.id)) == run_ids:
            return summary.id
    return None


def start_comparison(
    store: DataStore[...],
    project_id: models.ProjectId,
    name: str,
    run_ids: frozenset[models.RunId],
    *,
    layout: page_model.BasicExperimentPage | None,
) -> models.Page[Any, Any]:
    """Save a new comparison of the viewer's, with `layout`'s panels and columns (none, without one) but never its runs."""
    return store.create_comparison(
        page_model.BasicExperimentPage,
        models.NewPage[Any, Any](
            project_id=project_id,
            owner_id=get_current_user().id,
            name=name,
            panels=[] if layout is None else layout.panels,
            page_settings=page_model.DocumentSettings(
                hparam_columns=[] if layout is None else layout.document.hparam_columns
            ).merged_into({}),
        ),
        run_ids,
    )


def _start(
    run_ids: Collection[models.RunId],
    project_id: models.ProjectId,
    layout: page_model.BasicExperimentPage | None,
) -> Compared:
    """
    A new comparison of `run_ids`, named for the viewer, starting from `layout`'s panels and columns (never its runs).

    Unless the viewer already has one of exactly these runs: a click on a compare that is repeated, or made again while the
    comparison it opened is being adjusted, opens that one, rather than another copy of it.
    """
    store, me = get_data_store(), get_current_user().id
    existing = _own_comparison_of(store, project_id, me, frozenset(run_ids))
    if existing is not None:
        return Compared(
            relative_path(f"/comparison/{existing}"),
            notice("Already compared", "Opened your comparison of these runs.", color=NoticeColor.BLUE),
        )
    try:
        started = start_comparison(
            store,
            project_id,
            unique_comparison_name(store, project_id, me),
            frozenset(run_ids),
            layout=layout,
        )
    except ValueError as refused:
        return Compared(None, notice("Not started", str(refused), color=NoticeColor.RED))
    return Compared(relative_path(f"/comparison/{started.id}"), None)


def _add(run_ids: Collection[models.RunId], comparison_id: models.ViewId) -> Compared:
    """Add `run_ids` to the comparison, and go to it."""
    store = get_data_store()
    try:
        store.add_comparison_runs(comparison_id, frozenset(run_ids), added_by=get_current_user().id)
    except PermissionError:
        return Compared(
            None,
            notice(
                "Not yours to change",
                "Only its owner, or an editor of a shared comparison, can add runs to it.",
                color=NoticeColor.RED,
            ),
        )
    except ValueError as refused:
        return Compared(None, notice("Not added", str(refused), color=NoticeColor.RED))
    return Compared(relative_path(f"/comparison/{comparison_id}"), None)


def compare(
    request: _run_list.RunActionRequest,
    *,
    project_id: models.ProjectId,
    layout: page_model.BasicExperimentPage | None,
    here: models.ViewId | None = None,
) -> Compared:
    """
    Do what `request` asks to compare, in the project `project_id`.

    `layout` is the page the request was made on, whose panels and columns a new comparison starts with; `None` where there
    is none (the project page). `here` is the editable comparison on screen, if the request was made on one: then what is
    compared is added to it, and no new comparison (a view with new runs in it) is made.
    """
    match request.action:
        case _run_list.RunAction.COMPARE_NEW if here is not None:
            return _add_here(request.run_ids, here)
        case _run_list.RunAction.COMPARE_NEW:
            return _start(request.run_ids, project_id, layout)
        case _run_list.RunAction.COMPARE_ADD:
            if request.comparison_id is None:
                msg = f"{request.action} takes a comparison"
                raise ValueError(msg)
            return _add(request.run_ids, request.comparison_id)
        case _run_list.RunAction.COMPARE_PINS:
            if request.color is None:
                msg = f"{request.action} takes a colour"
                raise ValueError(msg)
            pinned = get_data_store().pinned_run_ids(
                project_id,
                colors=frozenset({request.color}),
                limit=ComparisonSettings().max_comparison_runs + 1,
            )
            if here is not None:
                return _add_here(pinned, here)
            return _start(pinned, project_id, layout)
        case (
            _run_list.RunAction.DRAW
            | _run_list.RunAction.HIDE
            | _run_list.RunAction.DIFF
            | _run_list.RunAction.DELETE
            | _run_list.RunAction.PIN
            | _run_list.RunAction.UNPIN
            | _run_list.RunAction.REMOVE
            | _run_list.RunAction.KEEP
            | _run_list.RunAction.RELEASE
            | _run_list.RunAction.TAG
            | _run_list.RunAction.UNTAG
        ):
            msg = f"{request.action} is not a comparison"
            raise ValueError(msg)
