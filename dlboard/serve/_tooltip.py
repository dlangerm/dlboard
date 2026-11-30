"""
A hint shown over an element while it is hovered or focused: dlboard's stand-in for `dmc.Tooltip` (#878).

A Mantine Tooltip is a component whose class sets `dashChildrenUpdate`, which dash-renderer re-checks against the whole
layout, path by path, on every action dispatched: each one on a page made every update of the page slower, and a page of
charts carried several a chart (#866). `tooltip` wraps its target in a plain span marked with the label instead, and one
floating hint for the whole page (`hint.js`, a plain script) shows the label of whatever marked element the pointer or the
keyboard is on, placed in the viewport as Mantine's portal places it, so it is never clipped by the table or modal its
target is in. The forbid-strings hook refuses `dmc.Tooltip`.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, cast

from dash import html

if TYPE_CHECKING:
    from dash.development.base_component import Component

HINT_JS: Final = Path(__file__).with_name("hint.js")
"""The page's one floating hint, served on every page (`app.py`)."""


def tooltip(
    children: Component,
    *,
    label: str,
    multiline: bool = False,
    width: int | None = None,
    open_delay_ms: int | None = None,
) -> html.Span:
    """
    `children`, with `label` shown over it while it is hovered or focused: `dmc.Tooltip`'s use, without its cost.

    `multiline` lets a long label wrap (at `width` pixels, if given), as Mantine's does; one that is not still wraps at a
    width no screen is narrower than. `open_delay_ms` is how long the pointer rests first (Mantine's `openDelay`).
    """
    marks = hint_attributes(label, multiline=multiline, width=width, open_delay_ms=open_delay_ms)
    return html.Span(children, className="dl-hint", **cast("dict[str, Any]", marks))


def hint_attributes(
    label: str, *, multiline: bool = False, width: int | None = None, open_delay_ms: int | None = None
) -> dict[str, str]:
    """
    What marks an element as having `label` for a hint, as `tooltip` marks its span.

    For a plain `html` element to carry itself, unwrapped: `html.Button(..., **hint_attributes("..."))`. A script marks an
    element it builds the same way, with `element.dataset.dlHint`.
    """
    return {
        "data-dl-hint": label,
        **({"data-dl-hint-multiline": ""} if multiline else {}),
        **({"data-dl-hint-width": str(width)} if width is not None else {}),
        **({"data-dl-hint-delay": str(open_delay_ms)} if open_delay_ms is not None else {}),
    }
