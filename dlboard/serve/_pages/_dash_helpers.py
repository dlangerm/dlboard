"""Small shared helpers: pattern-matched (`ALL`) Dash callbacks, plus a couple of reused components."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

import dash_mantine_components as dmc
import pendulum
from dash import Input, Output, State, ctx, html
from dash.exceptions import PreventUpdate
from pydantic import BaseModel

from dlboard import models
from dlboard._compat import StrEnum
from dlboard.serve import ClientsideScript, Icon, icon, tooltip
from dlboard.serve import _constants as constants

if TYPE_CHECKING:
    from collections.abc import Mapping

    from dash import Dash
    from dash.development.base_component import Component

    from dlboard.serve._component_ids import ButtonId, ValueId


def tooltipped_action_icon(  # noqa: PLR0913
    name: Icon,
    *,
    component_id: str | Mapping[str, Any],
    label: str,
    color: str = "gray",
    size: str = "sm",
    disabled: bool = False,
    data: Mapping[str, str] | None = None,
) -> Component:
    """
    A hover-tooltipped `ActionIcon`.

    The shared fixture for every icon-only edit/delete/suggest control across the app, so each one
    doesn't need to remember to wrap itself in a hint -- an icon with no visible label is
    otherwise not self-explanatory. The hint text doubles as the button's accessible name.
    `data` is its `data-*` attributes, which a script finds it by.

    Its hint is a `tooltip`, not a `dmc.Tooltip`: every chart's header carries four of these, and a Mantine Tooltip is a
    component dash-renderer re-checks against the whole layout on every update of the page (#866).
    """
    return tooltip(
        dmc.ActionIcon(
            icon(name),
            id=component_id if isinstance(component_id, str) else dict(component_id),
            n_clicks=0,
            variant="subtle",
            size=size,
            color=color,
            disabled=disabled,
            **cast("dict[str, Any]", {"aria-label": label, **(data or {})}),
        ),
        label=label,
    )


LIVE_WINDOW = pendulum.duration(minutes=5)
"""Data arriving within this long ago marks a project/experiment as live (a pulsing dot)."""


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def entity_card(
    *,
    title: str,
    description: str,
    href: str,
    stats: models.ActivityStats,
    class_name: str,
) -> Component:
    """
    A whole-card link to a project/experiment: name, description, and an at-a-glance activity line.

    The entire card is the click target (not a button inside it), and `stats` reads as e.g.
    "3 experiments · 12 runs · active 3 minutes ago", with a live dot when data arrived within
    `LIVE_WINDOW`.
    """
    match stats:
        case models.ProjectStats():
            counts = {"experiment": stats.experiment_count, "run": stats.run_count}
        case models.ActivityStats():
            counts = {"run": stats.run_count}
    # Measured against an explicit UTC "now": left implicit (no `other`), pendulum reported a
    # 2-minutes-old UTC timestamp as "1 hour ago" here (see `entity_card_test.py`).
    now = pendulum.now("UTC")
    last_seen = pendulum.instance(stats.last_activity_at) if stats.last_activity_at else None
    activity = (
        f"active {last_seen.diff_for_humans(now, absolute=True)} ago" if last_seen else "no activity yet"
    )
    live = last_seen is not None and now - last_seen < LIVE_WINDOW
    return dmc.Anchor(
        dmc.Card(
            [
                dmc.Group(
                    [
                        dmc.Text(title, fw=600, truncate="end"),
                        tooltip(html.Span(className="dl-live-dot"), label="Receiving data") if live else None,
                    ],
                    justify="space-between",
                    wrap="nowrap",
                ),
                dmc.Text(description or "No description", size="sm", c="dimmed", lineClamp=2, mt=4),
                dmc.Text(
                    " · ".join([*(_plural(n, noun) for noun, n in counts.items()), activity]),
                    size="xs",
                    c="dimmed",
                    mt="auto",
                    pt="md",
                    className="dl-tabular",
                ),
            ],
            padding="lg",
            h="100%",
        ),
        href=href,
        underline="never",
        c="inherit",
        className=f"dl-card-link {class_name}",
        **cast("dict[str, Any]", {"aria-label": title}),
    )


def section_label(text: str) -> dmc.Text:
    """A small, quiet uppercase heading that groups a list (the navbar's Experiments, Runs, ...)."""
    return dmc.Text(text, size="xs", fw=600, c="dimmed", tt="uppercase", className="dl-section-label")


class NoticeColor(StrEnum):
    """A notification's colour: a Mantine theme colour, named as Mantine names it."""

    GREEN = "green"
    RED = "red"
    YELLOW = "yellow"
    BLUE = "blue"
    GRAY = "gray"


def notice(
    title: str,
    message: str,
    *,
    color: NoticeColor = NoticeColor.YELLOW,
    auto_close_ms: int = 5_000,
) -> list[dict[str, Any]]:
    """
    A notification for a page's notifications container: shown now, closed after `auto_close_ms`.

    Its id is its title and message, so the same notice shown twice while it is still up is shown once.
    """
    return [
        {
            "action": "show",
            "id": f"{title}-{message}",
            "title": title,
            "message": message,
            "color": color,
            "autoClose": auto_close_ms,
        }
    ]


class TriggeredId(BaseModel, frozen=True, extra="forbid"):
    """A pattern-matched component's id, as the browser sends it back: its `type`, and each key a subclass adds."""

    type: str


def require_triggered_id[M: BaseModel](shape: type[M]) -> M:
    """
    `ctx.triggered_id` validated as `shape`, or `PreventUpdate` if nothing meaningfully triggered.

    Dash still fires pattern-matched callbacks when a listened component is created with its
    property at a falsy default (e.g. a freshly-rendered button's `n_clicks=0`); checking
    `ctx.triggered[0]["value"]` distinguishes that no-op firing from an actual click/change.
    """
    if not ctx.triggered_id or not ctx.triggered[0]["value"]:  # pyrefly: ignore [unsupported-operation]
        raise PreventUpdate
    return shape.model_validate(ctx.triggered_id)


def copy_button(value: str, *, class_name: str = "") -> dmc.CopyButton:
    """A button that copies `value`, and says so."""
    return dmc.CopyButton(
        value=value,
        children=[icon(Icon.COPY), " Copy"],
        copiedChildren=[icon(Icon.COPIED), " Copied"],
        color="gray",
        copiedColor="green",
        variant="subtle",
        size="compact-xs",
        className=class_name,
    )


type Spacing = Literal["sm", "md", "lg"]
"""One of Mantine's own sizes, as the dialogs use them."""


def dialog_buttons(
    action: dmc.Button, *, cancel: str | None, mt: Spacing | Literal[0] = 0, class_name: str = ""
) -> dmc.Group:
    """The row a dialog ends in: the button that leaves it (see `register_open_on_click`), if any, and what it is for."""
    leave: list[Component] = [] if cancel is None else [dmc.Button("Cancel", id=cancel, variant="default")]
    return dmc.Group([*leave, action], justify="flex-end", mt=mt, className=class_name)


def dialog(  # noqa: PLR0913 -- its id and title, then each part a dialog can have
    dialog_id: str,
    title: str | Component,
    *body: Component,
    action: dmc.Button,
    cancel: str | None = None,
    gap: Spacing = "md",
    size: Spacing | int = "md",
) -> dmc.Modal:
    """A dialog, closed until something opens it: `body`, then its buttons (`dialog_buttons`), `gap` apart."""
    content = dmc.Stack([*body, dialog_buttons(action, cancel=cancel)], gap=gap)
    return dmc.Modal(id=dialog_id, title=title, opened=False, children=content, size=size)


_OPEN_ON_CLICK_JS = ClientsideScript(Path(__file__).with_name("open_on_click.js"))


def register_open_on_click(
    app: Dash, dialog: str, button: str, *, opened: bool = True, allow_optional: bool = False
) -> None:
    """Open `dialog` (close it, if not `opened`) as `button` is clicked, in the browser: the server is not asked."""
    app.clientside_callback(
        _OPEN_ON_CLICK_JS.bind(opened),
        Output(dialog, "opened", allow_duplicate=True),
        Input(button, "n_clicks", allow_optional=allow_optional),
        prevent_initial_call=True,
    )


_NAVIGATE_JS = ClientsideScript(Path(__file__).with_name("navigate.js"))


def register_navigate(app: Dash, destination: str) -> None:
    """
    Go to the address a server callback writes to the `dcc.Store` `destination`, as an in-app link does.

    A server callback with the app shell's `location` among its outputs is called as the page it listens to is drawn,
    though nothing was asked: its inputs are new, and its output is not in the page. Writing a store in the page instead,
    and going from there in the browser, is not. The id must be in the layout the page returns.
    """
    app.clientside_callback(
        _NAVIGATE_JS.source,
        Output(constants.LOCATION_ID, "href", allow_duplicate=True),  # always there, never written
        Input(destination, "data"),
        prevent_initial_call=True,
    )


_SYNC_TAB_URL_JS = ClientsideScript(Path(__file__).with_name("sync_tab_url.js"))


def register_tab_url(app: Dash, tabs: ValueId[Any]) -> None:
    """Keep the tab a page's `tabs` are on in its address as `?tab=`, which its `layout()` opens it on: a reload or a link."""
    app.clientside_callback(
        _SYNC_TAB_URL_JS.source,
        Output(tabs, "className"),  # never written: the script returns `no_update`
        Input(tabs, "value"),
        prevent_initial_call=True,
    )


ONCE_TYPING_PAUSES_JS = ClientsideScript(Path(__file__).with_name("once_typing_pauses.js"))
"""
Writes to a store each time an input it listens to changes: at once, or once typing in it pauses for the time bound to it.

For a text or number input whose value is also read by a button. A `debounce` on the input would make the button miss
what was typed just before it; with this the input says it on every key, and only what listens to the store waits.
"""


def busy_while_running[P](button: ButtonId[P]) -> list[tuple[Output, bool, bool]]:
    """
    A callback's `running=` argument: `button` shows its spinner, and can't be clicked again, until it returns.

    For a button whose callback can take a while (rebuilding a big experiment's panel area, say) and
    that sits somewhere a page's own loading overlay can't be seen, such as under a modal -- without
    this it sits there looking like it did nothing.
    """
    return [(Output(button, "loading"), True, False)]


class CallbackStates(BaseModel, frozen=True, extra="forbid"):
    """
    What a callback reads, as one value it validates: each field is `Annotated` with the `State` it is read from.

    A callback lists `states()` where it would list them, Dash hands back one dict of what the browser sent, and the
    callback's first line is `model_validate` of it -- so a malformed one fails where it arrives, not as a `KeyError`
    deep inside (a callback that reads nothing else gets it as keyword arguments, `**states`). A callback that would
    take more arguments than ruff's `max-args` groups them this way; a field read from an `Input` rather than a `State`
    also fires the callback.
    """

    @classmethod
    def states(cls) -> dict[str, Input | State]:
        def read_from(metadata: list[Any]) -> Input | State:
            (dependency,) = (m for m in metadata if isinstance(m, Input | State))
            return dependency

        return {name: read_from(field.metadata) for name, field in cls.model_fields.items()}


def pager_props(pages: int, page: int) -> dict[str, Any]:
    """A `dmc.Pagination`'s props for `pages` pages with `page` showing: it is only there to use when there is more than one."""
    return {"total": pages, "value": min(page, pages), "style": {"display": "flex" if pages > 1 else "none"}}
