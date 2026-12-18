"""
The app shell's scripts: `preload.js`, `navbar_state.js`, `navbar_toggle.js`, `navbar_resize.js`, `density.js` and
`stale_page_banner.js`.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from urllib.parse import urljoin

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard.conftest import NO_UPDATE
from dlboard.models import ColorScheme
from dlboard.serve._backend._theme import DEFAULT_THEME
from dlboard.serve._density import _DENSITY_JS, DEFAULT_DENSITY, DENSITY_STORE_ID, Density
from dlboard.serve._stale_page import _BANNER_JS
from dlboard.serve.app import (
    _NAVBAR_RESIZE_JS,
    _NAVBAR_STATE_JS,
    _NAVBAR_TOGGLE_JS,
    _NAVBAR_WIDTH,
    _preload,
)

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_ONE_PAGE = settings(max_examples=30, suppress_health_check=[HealthCheck.function_scoped_fixture])
_WIDTH = _NAVBAR_WIDTH


@_ONE_PAGE
@given(
    default=st.sampled_from(ColorScheme),
    stored=st.none() | st.sampled_from(ColorScheme),
    density=st.none() | st.sampled_from(Density).map(json.dumps) | st.just("{not json"),
    dark=st.booleans(),
)
def test_the_page_is_painted_in_the_scheme_and_density_it_will_draw_in(
    script_page: ScriptPage, default: ColorScheme, stored: ColorScheme | None, density: str | None, dark: bool
) -> None:
    page = script_page.page
    theme = DEFAULT_THEME.model_copy(update={"default_color_scheme": default})
    html = _preload("<!DOCTYPE html><html><head></head><body></body></html>", theme)
    page.unroute("**/preloaded")
    page.route("**/preloaded", lambda route: route.fulfill(content_type="text/html", body=html))
    page.emulate_media(color_scheme="dark" if dark else "light")
    page.evaluate(
        "([scheme, density, key]) => { localStorage.clear(); "
        "if (scheme) localStorage.setItem('mantine-color-scheme-value', scheme); "
        "if (density) localStorage.setItem(key, density); }",
        [stored, density, DENSITY_STORE_ID],
    )

    page.goto(urljoin(page.url, "/preloaded"))

    scheme = stored or default
    painted = ("dark" if dark else "light") if scheme is ColorScheme.AUTO else scheme
    kept = Density(json.loads(density)) if density and density.startswith('"') else DEFAULT_DENSITY
    assert page.evaluate("[...document.documentElement.attributes].map((a) => [a.name, a.value])") == [
        ["data-mantine-color-scheme", painted],
        ["data-dl-density", kept],
    ]


@_ONE_PAGE
@given(
    path=st.sampled_from(["/", "/admin", "/project/1", "/experiment/2", "/comparison/3", "/projects"]),
    collapsed=st.none() | st.booleans(),
    width=st.none() | st.integers(min_value=0, max_value=3000),
)
def test_the_navbar_is_shown_only_where_it_has_something_to_show(
    script_page: ScriptPage, path: str, collapsed: bool | None, width: int | None
) -> None:
    viewport = script_page.page.evaluate(
        "(width) => { window.dlNavbarWidth = width; return window.innerWidth; }", _WIDTH._asdict()
    )

    shown = script_page.call(_NAVBAR_STATE_JS.source, path, collapsed, width)

    in_project = path.startswith(("/project/", "/experiment/", "/comparison/"))
    hidden = not in_project or bool(collapsed)
    navbar = {
        "width": _WIDTH.clamp(width, viewport) if width else _WIDTH.default,
        "breakpoint": "sm",
        "collapsed": {"mobile": hidden, "desktop": hidden},
    }
    assert shown == [navbar, {} if in_project else {"display": "none"}]


@pytest.mark.parametrize(
    ("clicks", "collapsed", "now"),
    [(None, False, NO_UPDATE), (0, True, NO_UPDATE), (1, False, True), (2, True, False), (3, None, True)],
)
def test_the_toggle_flips_the_navbar_once_clicked(
    script_page: ScriptPage, clicks: int | None, collapsed: bool | None, now: object
) -> None:
    assert script_page.call(_NAVBAR_TOGGLE_JS.source, clicks, collapsed) == now


_HELD = "['--app-shell-navbar-width', '--app-shell-navbar-offset'].map((name) => document.getElementById('appshell').style.getPropertyValue(name))"
"""The width variables the drag holds on the shell: Mantine's own, which size the navbar and offset the page beside it."""


@pytest.mark.parametrize("to_x", [100, 400, 2000])
def test_a_dragged_navbar_moves_the_page_with_it_and_keeps_the_width_it_was_dropped_at(
    script_page: ScriptPage, to_x: int
) -> None:
    """The drag holds the shell's width variables (`_HELD`) until Mantine has taken the dropped width over."""
    page = script_page.page
    viewport = page.evaluate(
        """(width) => {
            window.dlNavbarWidth = width;
            document.body.innerHTML =
                '<div id="appshell"><nav id="navbar" style="width: 340px; height: 100px"></nav></div>' +
                '<div id="navbar-resize-handle" style="position: fixed; left: 335px; top: 0; width: 10px; height: 100px"></div>';
            return window.innerWidth;
        }""",
        _WIDTH._asdict(),
    )
    script_page.load(_NAVBAR_RESIZE_JS)

    page.mouse.move(340, 50)
    page.mouse.down()
    page.mouse.move(to_x, 50)
    dropped = _WIDTH.clamp(to_x, viewport)
    assert page.evaluate(_HELD) == [f"{dropped}px"] * 2
    page.mouse.up()

    assert script_page.set_props == [("navbar-width-store", {"data": dropped})]
    page.evaluate(f"document.documentElement.style.setProperty('--app-shell-navbar-width', '{dropped}px')")
    page.wait_for_function(f"{_HELD}.every((value) => value === '')")


@_ONE_PAGE
@given(
    by_control=st.booleans(),
    stored=st.sampled_from(Density),
    chosen=st.none() | st.sampled_from(Density),
)
def test_a_density_chosen_is_stored_and_shown_and_a_stored_one_is_only_shown(
    script_page: ScriptPage, by_control: bool, stored: Density, chosen: Density | None
) -> None:
    script_page.page.evaluate("document.documentElement.removeAttribute('data-dl-density')")
    fired = {"dl-density-control.value" if by_control else f"{DENSITY_STORE_ID}.data": None}

    returned = script_page.call(_DENSITY_JS.source, stored, chosen, triggered=fired)

    stamped = chosen if by_control and chosen else None
    assert returned == ([stamped, NO_UPDATE] if stamped else [NO_UPDATE, stored])
    assert script_page.page.evaluate("document.documentElement.getAttribute('data-dl-density')") == stamped


@pytest.mark.parametrize("asked_by", ["string", "URL", "Request"])
@pytest.mark.parametrize(("status", "shown"), [(409, 1), (200, 0), (500, 0)])
def test_a_callback_refused_as_stale_shows_one_reload_prompt(
    script_page: ScriptPage, asked_by: str, status: int, shown: int
) -> None:
    page = script_page.page
    page.route("**/_dash-update-component", lambda route: route.fulfill(status=status, body="{}"))
    script_page.load(_BANNER_JS)

    page.evaluate(
        """async (askedBy) => {
            const url = new URL("/_dash-update-component", location.href);
            const input = { string: url.href, URL: url, Request: new Request(url) }[askedBy];
            await fetch(input, { method: "POST" });
            await fetch(url.href, { method: "POST" });
        }""",
        asked_by,
    )

    assert page.locator("#dl-stale-page[role=alert]").count() == shown
