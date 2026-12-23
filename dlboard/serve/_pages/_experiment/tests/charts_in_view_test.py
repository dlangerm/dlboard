"""Which charts a page asks for, and when: `charts_in_view.js`, in a page of lanes and loaders with no server behind it."""

from __future__ import annotations

import html
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from dlboard.conftest import dom_id
from dlboard.serve._pages._experiment import _chart_lanes
from dlboard.serve._pages._experiment._chart_lanes import CHART_LANE, CHART_LANES
from dlboard.serve._pages._experiment._chart_view import CHART_WAITING, ChartTargetData, WaitingID

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_SCRIPT = Path(_chart_lanes.__file__).with_name("charts_in_view.js")
_CHARTS = 20
_IN_VIEW = 4  # 200px each, in a window of 700


def _place(index: int, wait: str = "a") -> str:
    return dom_id(CHART_WAITING.of(ChartTargetData(panel="p", index=index), wait))


def _page(script_page: ScriptPage) -> None:
    script_page.page.set_viewport_size({"width": 800, "height": 700})
    script_page.page.set_content(
        "".join(
            f'<div class="dl-chart-lane" data-busy="" id="{html.escape(dom_id(CHART_LANE.of(lane)))}"></div>'
            for lane in range(CHART_LANES)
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


def _asked(script_page: ScriptPage) -> list[int | None]:
    """The charts asked for so far, in order."""
    return [
        WaitingID.model_validate_json(str(props["data-ask"])).index for _lane, props in script_page.set_props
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
            for (const place of drawn ? latest.values() : []) {
                document.getElementById(place)?.replaceChildren("drawn");
            }
        }""",
        drawn,
    )


def test_the_charts_in_view_are_asked_for_a_few_at_a_time_and_those_far_from_it_never(
    script_page: ScriptPage,
) -> None:
    _page(script_page)
    assert _asked(script_page) == list(range(CHART_LANES))  # and no more until one is answered

    for _ in range(_CHARTS):
        before = len(_asked(script_page))
        _answer(script_page)
        script_page.page.wait_for_timeout(50)
        assert len(_asked(script_page)) - before <= CHART_LANES

    asked = _asked(script_page)
    assert asked == sorted(set(asked), key=lambda i: i or 0)
    assert _IN_VIEW <= len(asked) < _IN_VIEW + 3  # one just below the fold is asked for too


def test_scrolling_up_and_down_asks_for_nothing_it_passes_and_for_nothing_twice(
    script_page: ScriptPage,
) -> None:
    """However a page is scrolled, a server is asked for what the viewer stops at, and once."""
    _page(script_page)
    first = _asked(script_page)

    for _ in range(3):
        for top in [*range(0, 3000, 600), *range(3000, 0, -600)]:
            script_page.page.evaluate("(top) => scrollTo(0, top)", top)
            script_page.page.wait_for_timeout(15)
    assert _asked(script_page) == first  # its lanes are out, and what scrolled by is not queued

    script_page.page.evaluate("scrollTo(0, 3000)")
    _settle(script_page)
    _answer(script_page)
    script_page.page.wait_for_timeout(50)

    # Where the viewer is now goes before what they left.
    assert _asked(script_page) == [*first, *range(15, 15 + CHART_LANES)]


def test_a_chart_that_does_not_come_says_so_and_is_asked_for_again_only_when_the_viewer_asks(
    script_page: ScriptPage,
) -> None:
    _page(script_page)

    for _ in range(4):
        _answer(script_page, drawn=False)
        script_page.page.wait_for_timeout(50)
    asked = _asked(script_page)
    script_page.page.wait_for_timeout(1200)
    failed = script_page.page.locator(".dl-chart-waiting[data-dl-failed]")
    assert failed.count() == len(set(asked))
    assert _asked(script_page) == asked == sorted(set(asked), key=lambda i: i or 0)  # not over and over

    failed.first.get_by_role("button").click()

    assert _asked(script_page) == [*asked, 0]


@pytest.mark.parametrize("while_asked", [True, False])
def test_a_chart_that_waits_again_is_asked_for_again(script_page: ScriptPage, *, while_asked: bool) -> None:
    """After an edit, or a run hidden, React can draw the new wait in the element of the last: only its id is new."""
    _page(script_page)
    if not while_asked:
        for _ in range(_CHARTS):
            _answer(script_page, drawn=False)
            script_page.page.wait_for_timeout(20)

    script_page.page.evaluate(
        "([old, id]) => { document.getElementById(old).id = id; }", [_place(0), _place(0, "b")]
    )
    _answer(script_page)
    _settle(script_page)

    asked = [WaitingID.model_validate_json(str(props["data-ask"])) for _lane, props in script_page.set_props]
    assert [at.wait for at in asked if at.index == 0] == ["a", "b"]
