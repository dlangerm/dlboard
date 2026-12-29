"""What a run list is asked to do, as the browser sends it."""

from __future__ import annotations

from typing import Any, Self

from pydantic import BaseModel, TypeAdapter, model_validator

from dlboard._compat import StrEnum
from dlboard.models import PinColor, RunId, TagName, ViewId


class RunAction(StrEnum):
    """One thing to do to some runs of a list."""

    DRAW = "draw"
    """Show the runs in the charts."""
    HIDE = "hide"
    """Take the runs out of the charts, leaving them in the list."""
    DIFF = "diff"
    """Open the A/B comparison of the runs' hyperparameters and metrics."""
    DELETE = "delete"
    """Delete the runs, after asking."""
    PIN = "pin"
    """Pin the runs as the viewer, in `color`."""
    UNPIN = "unpin"
    """Take the viewer's pin of `color` back from the runs."""
    REMOVE = "remove"
    """Take the runs out of the comparison they are listed in, leaving them in their experiments."""
    COMPARE_NEW = "compare_new"
    """Start a comparison of the runs, and go to it."""
    COMPARE_ADD = "compare_add"
    """Add the runs to the comparison whose id is `comparison_id`, and go to it."""
    COMPARE_PINS = "compare_pins"
    """Start a comparison of every run of the project pinned in `color`, whoever pinned it: it names no runs."""
    KEEP = "keep"
    """Keep the runs: no retention policy deletes them, and only an owner does."""
    RELEASE = "release"
    """Stop keeping the runs, so that retention may delete them again: an owner's to do."""
    TAG = "tag"
    """Tag the runs `tag`, for everyone in the project: an editor's to do."""
    UNTAG = "untag"
    """Take the tag `tag` off the runs: an editor's to do."""


class RunActionRequest(BaseModel, frozen=True, extra="forbid"):
    """An action on some runs, and when it was asked: so asking for the same one twice is two requests."""

    action: RunAction
    run_ids: frozenset[RunId]
    color: PinColor | None = None
    """The colour of the pin an action pins, unpins or compares the pinned runs of."""
    comparison_id: ViewId | None = None
    """The comparison `COMPARE_ADD` adds the runs to: only that action takes one."""
    tag: TagName | None = None
    """The tag `TAG` and `UNTAG` put on or take off the runs: only those actions take one."""
    at: int

    @model_validator(mode="after")
    def _takes_the_colour_or_comparison_its_action_takes(self) -> Self:
        if not self.run_ids and self.action is not RunAction.COMPARE_PINS:
            msg = f"{self.action} needs a run to act on"
            raise ValueError(msg)
        if (self.tag is None) == (self.action in {RunAction.TAG, RunAction.UNTAG}):
            msg = f"{self.action} takes a tag only if it tags"
            raise ValueError(msg)
        match self.action:
            case (
                RunAction.DRAW
                | RunAction.HIDE
                | RunAction.DIFF
                | RunAction.DELETE
                | RunAction.REMOVE
                | RunAction.COMPARE_NEW
                | RunAction.KEEP
                | RunAction.RELEASE
                | RunAction.TAG
                | RunAction.UNTAG
            ):
                if self.color is not None or self.comparison_id is not None:
                    msg = f"{self.action} takes no colour or comparison"
                    raise ValueError(msg)
            case RunAction.PIN | RunAction.UNPIN | RunAction.COMPARE_PINS:
                if self.color is None or self.comparison_id is not None:
                    msg = f"{self.action} takes a colour and no comparison"
                    raise ValueError(msg)
            case RunAction.COMPARE_ADD:
                if self.comparison_id is None or self.color is not None:
                    msg = f"{self.action} takes a comparison and no colour"
                    raise ValueError(msg)
        return self


class _SeededSelection(BaseModel, frozen=True, extra="forbid"):
    """A grid's `selectedRows` as the page seeds it, before ag-grid has reported its own: the runs by id."""

    ids: list[RunId] = []


class _SelectedRow(BaseModel, frozen=True, extra="ignore"):
    """A row ag-grid reports selected: a run's row, whatever else its columns hold."""

    run_id: RunId


_SELECTION: TypeAdapter[_SeededSelection | list[_SelectedRow] | None] = TypeAdapter(
    _SeededSelection | list[_SelectedRow] | None
)


def selected_run_ids(selected_rows: list[dict[str, Any]] | dict[str, Any] | None) -> frozenset[RunId]:
    """The runs a run list's grid has selected: its rows once ag-grid reports them, the ids it was seeded with until then."""
    match _SELECTION.validate_python(selected_rows):
        case None:
            return frozenset()
        case _SeededSelection(ids=ids):
            return frozenset(ids)
        case rows:
            return frozenset(row.run_id for row in rows)
