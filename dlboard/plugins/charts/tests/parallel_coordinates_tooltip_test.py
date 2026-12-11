"""Parallel coordinates' hover card, `parallel_coordinates_tooltip.js`: the run of the line Plotly says is under the cursor."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from dlboard.plugins.charts._chart_tooltip import _SCRIPT as _CHART_TOOLTIP
from dlboard.plugins.charts._chart_tooltip import _STYLES as _CARD_STYLES
from dlboard.plugins.charts.parallel_coordinates import _SCRIPT, ParallelCoordinatesHover, _LineRun

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_HOVER = ParallelCoordinatesHover(
    metric="loss/val",
    runs=[
        _LineRun(name="lr=1e-2", color="rgb(1, 2, 3)", value=0.35091),
        _LineRun(name="lr=3e-4", color="rgb(4, 5, 6)", value=0.95062),
    ],
)


@pytest.fixture
def lines(script_page: ScriptPage) -> ScriptPage:
    """A blank page with the script, and a stand-in for a drawn graph: its figure's `meta`, and Plotly's events."""
    script_page.load(_CHART_TOOLTIP, _SCRIPT)
    script_page.page.add_style_tag(path=_CARD_STYLES)
    script_page.page.evaluate(
        """(meta) => {
            const graph = document.createElement("div");
            graph.className = "js-plotly-plot";
            graph.style.cssText = "width: 400px; height: 300px";
            graph.layout = { meta };
            // Plotly's emitter, with Dash's listeners on it already: its hover's reads the event's `points`.
            const dash = (data) => data.points.length;
            graph.listeners = { plotly_hover: [dash], plotly_unhover: [() => {}] };
            graph._ev = { prependListener: (event, handler) => graph.listeners[event].unshift(handler) };
            window.emit = (event, data) => { for (const listener of graph.listeners[event]) listener(data); };
            const chart = document.createElement("div");
            chart.className = "dl-parallel-coordinates";
            chart.append(graph);
            document.body.append(chart);

        }""",
        _HOVER.model_dump(mode="json"),
    )
    script_page.page.mouse.move(100, 100)  # onto the graph: the script listens to it from here on
    return script_page


@pytest.mark.parametrize("line", [0, 1])
def test_the_card_names_the_run_of_the_line_plotly_picked_and_its_value_of_the_metric(
    lines: ScriptPage, line: int
) -> None:
    lines.page.evaluate("(line) => window.emit('plotly_hover', { curveNumber: line })", line)

    card = lines.page.locator(".dl-parallel-coordinates-tooltip")
    expect(card.locator(".dl-chart-tooltip-title")).to_have_text("loss/val")
    expect(card.locator(".dl-chart-tooltip-label")).to_have_text(_HOVER.runs[line].name)
    expect(card.locator(".dl-chart-tooltip-value")).to_have_text(f"{_HOVER.runs[line].value:.4}")
    expect(card.locator(".dl-chart-tooltip-swatch line")).to_have_attribute("stroke", _HOVER.runs[line].color)


def test_the_card_follows_the_cursor_and_goes_with_the_line_or_the_cursor(lines: ScriptPage) -> None:
    card = lines.page.locator(".dl-parallel-coordinates-tooltip")
    lines.page.evaluate("() => window.emit('plotly_hover', { curveNumber: 0 })")
    left = "(card) => card.getBoundingClientRect().left"
    before = card.evaluate(left)
    lines.page.mouse.move(150, 120)
    assert card.evaluate(left) == before + 50

    lines.page.evaluate("() => window.emit('plotly_unhover', {})")
    expect(card).to_have_count(0)

    lines.page.evaluate("() => window.emit('plotly_hover', { curveNumber: 1 })")
    lines.page.mouse.move(600, 500)  # off the chart
    expect(card).to_have_count(0)
