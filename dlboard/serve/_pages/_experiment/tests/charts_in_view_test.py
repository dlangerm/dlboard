"""
Which charts a page asks for, and when, and which it puts back: `charts_in_view.js` and `charts_put_back.js`,
with no server behind them.
"""

from __future__ import annotations

import html
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from dash import Dash
from playwright.sync_api import expect

from dlboard.conftest import NO_UPDATE, dom_id, find_all_props
from dlboard.serve._pages._experiment import _chart_lanes
from dlboard.serve._pages._experiment._chart_lanes import (
    CHART_LANE,
    CHARTS_PUT_BACK_ID,
    CHARTS_RECHECK_ID,
    ChartLoadSettings,
    chart_lanes,
    register_chart_lanes,
)
from dlboard.serve._pages._experiment._chart_view import CHART_BODY, CHART_WAITING, ChartTargetData

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_SCRIPT = Path(_chart_lanes.__file__).with_name("charts_in_view.js")
_CHARTS = 20
_PER_PANEL = 3
_ASKED_FIRST = [[0, 1, 2], [3, 4]]
"""
What a page asks for as it opens: at 200px each in a window of 700, four are in view and one is just below the
fold.
"""


def _place(index: int, wait: str = "a") -> str:
    panel, at = divmod(index, _PER_PANEL)
    return dom_id(CHART_WAITING.of(ChartTargetData(panel=f"p{panel}", index=at), wait))


def _page(script_page: ScriptPage, height: int = 700) -> None:
    script_page.page.set_viewport_size({"width": 800, "height": height})
    script_page.page.set_content(
        "".join(
            f'<div class="dl-chart-lane" data-busy="" id="{html.escape(dom_id(CHART_LANE.of(lane)))}"></div>'
            for lane in range(ChartLoadSettings().panels_loaded_at_once)
        )
        + "".join(
            f"""<div style="height: 200px" data-chart-id="{i}"><div class="dl-chart-body">
<div id="{html.escape(_place(i))}"><div class="dl-chart-waiting">
<button style="height: 100px">Try again</button></div></div></div></div>"""
            for i in range(_CHARTS)
        )
    )
    script_page.load(_SCRIPT)
    _settle(script_page)


def _settle(script_page: ScriptPage) -> None:
    """Long enough for a chart that came into view to be asked for."""
    script_page.page.wait_for_timeout(350)


def _asked(script_page: ScriptPage) -> list[list[int]]:
    """The charts asked for so far, by their place on the page: a list for each request, in order."""
    return [
        [
            int(at.panel.removeprefix("p")) * _PER_PANEL + (at.index or 0)
            for at in _chart_lanes._PLACES.validate_json(str(props["data-ask"]))
        ]
        for _lane, props in script_page.set_props
    ]


def _answer(script_page: ScriptPage, *, drawn: bool = True) -> None:
    """Every request out ends, as Dash says of one (`running`): with its chart in its place, or with none."""
    script_page.page.evaluate(
        """async (drawn) => {
            const latest = new Map(window.dlSetProps.map(([id, props]) => [JSON.stringify(id), props["data-ask"]]));
            const lanes = [...document.getElementsByClassName("dl-chart-lane")];
            for (const lane of lanes) lane.setAttribute("data-busy", "true");
            await new Promise(requestAnimationFrame);
            for (const lane of lanes) lane.setAttribute("data-busy", "");
            for (const place of drawn ? [...latest.values()].flatMap((asked) => JSON.parse(asked)) : []) {
                document.getElementById(JSON.stringify(place))?.replaceChildren("drawn");
            }
        }""",
        drawn,
    )


@pytest.mark.parametrize("at_once", [1, 2, 3])
def test_a_panels_charts_in_view_are_asked_for_together_a_few_panels_at_a_time(
    script_page: ScriptPage, monkeypatch: pytest.MonkeyPatch, at_once: int
) -> None:
    """A chart by itself could share none of what it reads with the rest of its panel."""
    monkeypatch.setenv("DLBOARD_PANELS_LOADED_AT_ONCE", str(at_once))
    _page(script_page, height=1500)  # 8 in view, and one just below the fold: three panels
    panels = [[0, 1, 2], [3, 4, 5], [6, 7, 8]]
    assert _asked(script_page) == panels[:at_once]  # and no more until one is answered

    for _ in range(_CHARTS):
        _answer(script_page)
        script_page.page.wait_for_timeout(50)

    assert _asked(script_page) == panels


def test_a_page_has_as_many_lanes_as_the_setting_says_each_with_a_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DLBOARD_PANELS_LOADED_AT_ONCE", "3")
    app = Dash(__name__, suppress_callback_exceptions=True)
    register_chart_lanes(app)

    lanes = [dom_id(lane["id"]) for lane in find_all_props(chart_lanes(), lambda props: "data-ask" in props)]
    answered = [asked["id"] for callback in app._callback_list for asked in callback["inputs"]]
    assert lanes == [asked for asked in answered if CHART_LANE.type in asked]
    assert len(lanes) == 3


def test_scrolling_up_and_down_asks_for_nothing_it_passes_and_for_nothing_twice(
    script_page: ScriptPage,
) -> None:
    """
    However a page is scrolled, a server is asked for what the viewer stops at, once, and a panel's all
    together.
    """
    _page(script_page)
    assert _asked(script_page) == _ASKED_FIRST

    for _ in range(3):
        for top in [*range(0, 3000, 600), *range(3000, 0, -600)]:
            script_page.page.evaluate("(top) => scrollTo(0, top)", top)
            script_page.page.wait_for_timeout(15)
    assert _asked(script_page) == _ASKED_FIRST  # its lanes are out, and what scrolled by is not queued

    _answer(script_page)
    for top in range(0, 3001, 200):  # a row at a time, as a wheel does: each comes into view by itself
        script_page.page.evaluate("(top) => scrollTo(0, top)", top)
        script_page.page.wait_for_timeout(15)
    _settle(script_page)

    # Where the viewer stopped, from 3000 to 3700 px, and what is just out of it on either side.
    assert _asked(script_page) == [*_ASKED_FIRST, [15, 16, 17], [18, 19]]


def test_a_chart_that_does_not_come_says_so_and_is_asked_for_again_only_when_the_viewer_asks(
    script_page: ScriptPage,
) -> None:
    _page(script_page)

    for _ in range(4):
        _answer(script_page, drawn=False)
        script_page.page.wait_for_timeout(50)
    script_page.page.wait_for_timeout(1200)
    failed = script_page.page.locator(".dl-chart-waiting[data-dl-failed]")
    assert failed.count() == sum(len(asked) for asked in _ASKED_FIRST)
    assert _asked(script_page) == _ASKED_FIRST  # not over and over

    failed.first.get_by_role("button").click()

    assert _asked(script_page) == [*_ASKED_FIRST, [0]]


@pytest.mark.parametrize("while_asked", [True, False])
def test_a_chart_that_waits_again_is_asked_for_again(script_page: ScriptPage, *, while_asked: bool) -> None:
    """
    After an edit, or a run hidden, React can draw the new wait in the element of the last: only its id is
    new.
    """
    _page(script_page)
    if not while_asked:
        _answer(script_page, drawn=False)
        script_page.page.wait_for_timeout(20)

    script_page.page.evaluate(
        "([old, id]) => { document.getElementById(old).id = id; }", [_place(0), _place(0, "b")]
    )
    _answer(script_page)
    _settle(script_page)

    assert _asked(script_page) == [*_ASKED_FIRST, [0]]
    [again] = _chart_lanes._PLACES.validate_json(str(script_page.set_props[-1][1]["data-ask"]))
    assert again.wait == "b"


def test_a_chart_drawn_before_goes_back_in_its_place_at_once_unless_it_is_to_be_drawn_as_another(
    script_page: ScriptPage,
) -> None:
    """
    A tab gone back to: what was drawn is asked for by no lane, and the server only whether it has changed
    since.
    """
    _page(script_page)
    script_page.page.evaluate(
        """([body, first, again, edited]) => {
            document.body.innerHTML = `<div class="dl-chart-body"></div>`;
            const place = document.querySelector(".dl-chart-body");
            place.id = body;
            window.dash_component_api = { getLayout: () => ({ props: { children: ["the chart"] } }), stringifyId: (id) => id };
            const wait = (id, drawnAs) => {
                place.innerHTML = `<div data-dl-drawn-as="${drawnAs}"><div class="dl-chart-waiting">...</div></div>`;
                place.firstChild.id = id;
            };
            window.draw = () => { place.innerHTML = `drawn<div data-dl-drawn-as="x"></div>`; };
            window.wait = { again: () => wait(again, "x"), edited: () => wait(edited, "y") };
            window.dlSetProps.length = 0;
            wait(first, "x");
        }""",
        [dom_id(CHART_BODY.of("p", 0)), _place(0, "first"), _place(0, "again"), _place(0, "edited")],
    )
    _settle(script_page)

    script_page.page.evaluate("draw(); new Promise(requestAnimationFrame)")
    script_page.page.evaluate("wait.again()")
    script_page.page.wait_for_timeout(500)
    asked = [asked for asked, _props in script_page.set_props]
    assert [at for at in asked if isinstance(at, str)] == [CHARTS_PUT_BACK_ID, CHARTS_RECHECK_ID]
    places = [_place(1), _place(0, "again")]
    assert script_page.call(_chart_lanes._PUT_BACK_JS.source, 1, places) == [NO_UPDATE, ["the chart"]]
    assert script_page.call(_chart_lanes._PUT_BACK_JS.source, 2, places) == [NO_UPDATE, NO_UPDATE]

    script_page.page.evaluate("draw(); new Promise(requestAnimationFrame)")
    script_page.page.evaluate("wait.edited()")
    _settle(script_page)
    assert (
        script_page.page.evaluate("(place) => window.dlKeptCharts.take(place)", _place(0, "edited")) is None
    )
    assert [at for at, _props in script_page.set_props if isinstance(at, str)] == [
        CHARTS_PUT_BACK_ID,
        CHARTS_RECHECK_ID,
    ]


def test_a_loader_shows_only_once_its_empty_place_has_been_looked_at_for_a_while(
    script_page: ScriptPage,
) -> None:
    """Most charts come sooner, and a loader blinking in each place is more to look at than an empty one."""
    _page(script_page)
    script_page.page.add_style_tag(path=_SCRIPT.with_name("_experiment_page_hover.css"))
    script_page.page.evaluate(
        """() => {
            for (const place of document.getElementsByClassName("dl-chart-waiting")) {
                place.innerHTML = `<span class="mantine-Loader-root">...</span>`;
            }
        }"""
    )
    last = script_page.page.locator(".mantine-Loader-root").last
    first = script_page.page.locator(".mantine-Loader-root").first
    expect(first).to_have_css("opacity", "1")
    expect(last).to_have_css("display", "none")  # however long it has waited, out of view

    came_into_view = script_page.page.evaluate(
        """async () => {
            const place = [...document.getElementsByClassName("dl-chart-waiting")].at(-1);
            scrollTo(0, document.body.scrollHeight);
            while (!place.hasAttribute("data-dl-in-view")) await new Promise(requestAnimationFrame);
            return getComputedStyle(place.firstElementChild).opacity;
        }"""
    )

    assert came_into_view == "0"
    expect(last).to_have_css("opacity", "1")
