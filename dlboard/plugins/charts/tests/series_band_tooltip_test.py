"""The series band's tooltip, `series_band_tooltip.js`: the step it reads, the lines it lists and the one it brings out."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from playwright.sync_api import expect

from dlboard.plugins.charts._band_figure import _SCRIPT, SeriesBandHover, SpreadOf, _BandLine
from dlboard.plugins.charts._chart_tooltip import _SCRIPT as _CHART_TOOLTIP

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_ONE_PAGE = settings(max_examples=40, suppress_health_check=[HealthCheck.function_scoped_fixture])
_ROWS = 10
"""The most lines the tooltip lists (`MAX_ROWS`)."""


@pytest.fixture
def band(script_page: ScriptPage) -> ScriptPage:
    script_page.load(_CHART_TOOLTIP, _SCRIPT)
    return script_page


def _line(label: str, steps: list[int], medians: list[float], spread: float = 0.05) -> _BandLine:
    """A line whose quartiles are `spread` either side of its medians, and its extremes twice that."""
    return _BandLine(
        label=label,
        color="rgb(1, 2, 3)",
        dash="none",
        steps=steps,
        count=[4] * len(steps),
        minimum=[median - 2 * spread for median in medians],
        p25=[median - spread for median in medians],
        center=medians,
        p75=[median + spread for median in medians],
        maximum=[median + 2 * spread for median in medians],
        beside=None,
        minimum_key=[f"{label}/low"] * len(steps),
        maximum_key=[f"{label}/high"] * len(steps),
        outer=0,
        inner=0,
        strokes=[],
    )


def _readout(band: ScriptPage, lines: list[_BandLine], x: float, y: float) -> dict[str, Any]:
    hover = SeriesBandHover(
        title="m*",
        spread_of=SpreadOf.METRICS,
        fill_opacity=0.1,
        outer_at_rest=0,
        inner_at_rest=0.1,
        lines=lines,
    ).model_dump(mode="json")
    said = band.page.evaluate("([hover, x, y]) => window.dlSeriesBand.readout(hover, x, y)", [hover, x, y])
    return cast("dict[str, Any]", said)


@pytest.mark.parametrize(
    ("spread_of", "said"),
    [(SpreadOf.METRICS, ["7 metrics", "mean"]), (SpreadOf.SAMPLES, ["7 samples", "median"])],
)
def test_the_tooltip_says_what_the_line_spreads_and_the_average_it_is_not_drawn_through(
    band: ScriptPage, spread_of: SpreadOf, said: list[str]
) -> None:
    line = _line("a", [0], [0.5]).model_copy(update={"count": [7], "beside": [0.25]})
    hover = SeriesBandHover(
        title="m", spread_of=spread_of, fill_opacity=0.1, outer_at_rest=0, inner_at_rest=0.1, lines=[line]
    )

    card = band.page.evaluate(
        "hover => window.dlSeriesBand.card(hover, window.dlSeriesBand.readout(hover, 0, 0.5)).innerText",
        hover.model_dump(mode="json"),
    )

    assert all(part in card for part in [*said, "0.25"])


def test_the_tooltip_reads_the_nearest_step_and_each_line_at_its_own_nearest_until_it_ends(
    band: ScriptPage,
) -> None:
    lines = [_line("a", [0, 10, 20], [0.1, 0.2, 0.3]), _line("b", [0, 8, 16], [0.5, 0.6, 0.7])]

    # Between 8 and 10, as near either: the earlier. Line a never read 8, so it says what it read at 10.
    between = _readout(band, lines, 9, 0)
    assert between["step"] == 8
    assert {row["label"]: row["step"] for row in between["rows"]} == {"a": 10, "b": 8}

    # Past b's last step, b has nothing to say.
    past = _readout(band, lines, 19, 0)
    assert past["step"] == 20
    assert [row["label"] for row in past["rows"]] == ["a"]


def test_the_line_brought_out_is_the_one_whose_quartiles_the_cursor_is_in_before_the_nearest_median(
    band: ScriptPage,
) -> None:
    narrow = _line("narrow", [0], [0.5], spread=0.05)
    wide = _line("wide", [0], [0.7], spread=0.3)

    said = _readout(band, [narrow, wide], 0, 0.58)

    # 0.58 is nearer the narrow line's median, but inside the wide line's quartiles alone.
    assert said["focus"]["label"] == "wide"
    assert said["focus"]["maximumKey"] == "wide/high"


@_ONE_PAGE
@given(
    medians=st.lists(st.sampled_from([0.0, 0.25, 0.5, 1.0]), min_size=1, max_size=14),
    spreads=st.lists(st.sampled_from([0.0, 0.1, 0.5]), min_size=14, max_size=14),
    y=st.sampled_from([-0.5, 0.0, 0.2, 0.5, 0.9, 1.5]),
)
def test_the_tooltip_lists_the_highest_lines_and_brings_out_the_nearest_of_all(
    band: ScriptPage, medians: list[float], spreads: list[float], y: float
) -> None:
    lines = [
        _line(str(index), [0], [median], spread)
        for index, (median, spread) in enumerate(zip(medians, spreads[: len(medians)], strict=True))
    ]

    said = _readout(band, lines, 0, y)

    shown = [row["center"] for row in said["rows"]]
    assert shown == sorted(medians, reverse=True)[:_ROWS]
    assert said["more"] == max(len(medians) - _ROWS, 0)
    # Brought out, among every line (listed or not): the nearest by its quartiles, then its median, the first of ties.
    nearest = min(
        range(len(lines)),
        key=lambda i: (max(lines[i].p25[0] - y, y - lines[i].p75[0], 0), abs(lines[i].center[0] - y)),
    )
    assert said["focus"]["index"] == nearest


def test_the_tooltip_shows_again_each_time_the_cursor_comes_back_into_the_plot(
    script_page: ScriptPage,
) -> None:
    """It showed once only: the card it kept once the cursor left, gone from the page, was what the next replaced (#992)."""
    script_page.page.set_content(
        '<div class="dl-series-band"><div class="js-plotly-plot">'
        '<div class="nsewdrag" style="width: 200px; height: 100px"></div></div></div>'
    )
    script_page.load(_CHART_TOOLTIP, _SCRIPT)
    hover = SeriesBandHover(
        title="m*",
        spread_of=SpreadOf.METRICS,
        fill_opacity=0.1,
        outer_at_rest=0,
        inner_at_rest=0.1,
        lines=[_line("a", [0, 10], [0.1, 0.2])],
    ).model_dump(mode="json")
    script_page.page.evaluate(
        """hover => Object.assign(document.querySelector(".js-plotly-plot"),
            {data: [], layout: {meta: hover, xaxis: {range: [0, 10]}, yaxis: {range: [0, 1]}}})""",
        hover,
    )
    tip = script_page.page.locator(".dl-series-band-tooltip")

    for _ in range(3):
        script_page.page.mouse.move(60, 50)
        expect(tip).to_have_count(1)
        script_page.page.mouse.move(400, 400)
        expect(tip).to_have_count(0)
