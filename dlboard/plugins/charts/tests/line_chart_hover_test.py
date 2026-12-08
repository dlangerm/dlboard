"""A line chart's hover, `line_chart.js`: over the figures `LineChart` draws, in the plotly.js the app serves."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import plotly
import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from pydantic import BaseModel

from dlboard.conftest import themed_figure
from dlboard.models import RenderContext
from dlboard.plugins.charts import line_chart
from dlboard.plugins.charts._plotly_colors import _PATH as _PLOTLY_COLORS_JS
from dlboard.plugins.charts.line_chart import HOVER_JS_PATH, LineChart, LineChartSettings

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_PLOTLY_JS = Path(plotly.__file__).with_name("package_data") / "plotly.min.js"
_ONE_PAGE = settings(
    max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)

_PLOT = """async ([id, figure, style]) => {
    const graph = document.createElement("div");
    graph.id = id;
    graph.style.cssText = style;
    document.body.append(graph);
    const { data, layout } = window.dlPlotlyColors.resolve(figure);
    await Plotly.newPlot(graph, data, layout);
}"""

_HOVER = """async ([id, x]) => {
    const graph = document.getElementById(id);
    const { xaxis, yaxis } = graph._fullLayout;
    const box = graph.getBoundingClientRect();
    const clientX = box.left + xaxis._offset + xaxis.l2p(xaxis.d2l(x));
    const clientY = box.top + yaxis._offset + yaxis._length / 2;
    graph.querySelector(".nsewdrag").dispatchEvent(new PointerEvent("pointermove", { clientX, clientY, bubbles: true }));
    await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
}"""

_LEAVE = """async () => {
    document.body.dispatchEvent(new PointerEvent("pointermove", { clientX: 1, clientY: 1, bubbles: true }));
    await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
}"""

_TOOLTIP = """() => {
    const text = (row, part) => row.querySelector(`.dl-chart-tooltip-${part}`)?.textContent ?? null;
    const tooltip = document.querySelector(".dl-line-tooltip");
    return tooltip && {
        x: text(tooltip, "x"),
        rows: [...tooltip.querySelectorAll(".dl-chart-tooltip-row")].map((row) => [text(row, "name"), text(row, "value"), text(row, "source")]),
        more: text(tooltip, "more"),
    };
}"""

_CURSORS = """() => [...document.querySelectorAll(".dl-line-cursor")].map((line) => {
    const graph = line.closest(".js-plotly-plot");
    const { xaxis } = graph._fullLayout;
    const left = line.getBoundingClientRect().left;
    return [graph.id, { at: xaxis.p2l(left - graph.getBoundingClientRect().left - xaxis._offset), left }];
})"""


@pytest.fixture
def charts(script_page: ScriptPage) -> ScriptPage:
    """A page with Plotly, the theme's colours and the hover in it, as a page of line charts has them."""
    script_page.load(_PLOTLY_JS, _PLOTLY_COLORS_JS, HOVER_JS_PATH)
    script_page.page.add_style_tag(path=Path(line_chart.__file__).with_name("line_chart.css"))
    return script_page


def _figure(settings: LineChartSettings, df: pd.DataFrame, sync_group: str = "") -> dict[str, Any]:
    """The figure the server sends of `settings`, in a panel of `sync_group` (none, by default)."""
    return themed_figure(LineChart.render_in(settings, df, RenderContext(sync_group=sync_group))).raw


def _plot(
    page: ScriptPage, chart_id: str, figure: dict[str, Any], style: str = "width: 600px; height: 300px"
) -> None:
    page.page.evaluate(_PLOT, [chart_id, figure, style])


class _Tooltip(BaseModel, frozen=True):
    """What the tooltip shows: the hovered x, a row per run (its name, its value, where that was logged), and how many more."""

    x: str
    rows: list[tuple[str, str, str | None]]
    more: str | None


def _tooltip(page: ScriptPage) -> _Tooltip | None:
    shown = page.page.evaluate(_TOOLTIP)
    return _Tooltip.model_validate(shown) if shown else None


def _logged(logged: dict[int, set[int]]) -> pd.DataFrame:
    """Each run's `loss` at the steps it logged: `10 * step + run`, so a value says where it came from."""
    return pd.DataFrame(
        [
            {"run_id": run, "step": step, "loss": 10.0 * step + run}
            for run, steps in logged.items()
            for step in steps
        ]
    )


@_ONE_PAGE
@given(
    logged=st.dictionaries(st.integers(1, 4), st.sets(st.integers(0, 20), min_size=1), min_size=1),
    pick=st.integers(0, 100),
)
@example(logged={1: {0, 10}, 2: {4}}, pick=1)  # run 1 at its nearest step, before the hovered one
@example(logged={1: {0, 10}, 2: {5}}, pick=1)  # run 1 at the earlier of two as near
def test_hovering_a_logged_step_lists_each_run_within_its_range_at_its_nearest_logged_value(
    charts: ScriptPage, logged: dict[int, set[int]], pick: int
) -> None:
    """
    Each run that logged on both sides of the hovered step (or at it) is listed at its nearest value, the earlier of two
    as near, saying where that was logged when it was not at the hovered step; highest first.
    """
    steps = sorted(set().union(*logged.values()))
    step = steps[pick % len(steps)]
    charts.page.evaluate("() => document.body.replaceChildren()")
    _plot(
        charts, "c1", _figure(LineChartSettings(column="loss", x_axis="step", sample=False), _logged(logged))
    )

    charts.page.evaluate(_HOVER, ["c1", step])

    nearest = {
        run: min(own, key=lambda at: (abs(at - step), at))
        for run, own in logged.items()
        if min(own) <= step <= max(own)
    }
    listed = sorted(nearest, key=lambda run: -(10 * nearest[run] + run))
    assert _tooltip(charts) == _Tooltip(
        x=str(step),
        rows=[
            (
                f"Run {run}",
                f"{10 * nearest[run] + run:,}",
                None if nearest[run] == step else f"@ {nearest[run]}",
            )
            for run in listed
        ],
        more=None,
    )


def test_the_tooltip_lists_ten_runs_with_what_each_logged_beside_its_smoothed_value_and_says_how_many_more(
    charts: ScriptPage,
) -> None:
    df = pd.DataFrame(
        [{"run_id": run, "step": step, "loss": run + step} for run in range(1, 13) for step in (0, 1)]
    )
    _plot(
        charts,
        "c1",
        _figure(LineChartSettings(column="loss", x_axis="step", sample=False, smoothing=0.5), df),
    )

    charts.page.evaluate(_HOVER, ["c1", 1])

    tooltip = _tooltip(charts)
    assert tooltip is not None
    assert len(tooltip.rows) == 10
    name, value, _ = tooltip.rows[0]
    assert name == "Run 12"
    assert value.endswith(" (13)")  # what it logged, beside its smoothed value
    assert tooltip.more == "+2 more"


@_ONE_PAGE
@given(seconds=st.integers(-3 * 86400, 3 * 86400))
def test_a_time_axis_names_the_hovered_x_as_the_duration_it_is(charts: ScriptPage, seconds: int) -> None:
    charts.page.evaluate("() => document.body.replaceChildren()")
    df = pd.DataFrame({"run_id": [1], "step": [0], "elapsed": [seconds], "loss": [1.0]})
    figure = _figure(LineChartSettings(column="loss", x_axis="elapsed", x_axis_type="time"), df)
    _plot(charts, "c1", figure)

    charts.page.evaluate(_HOVER, ["c1", figure["data"][0]["x"][0]])

    tooltip = _tooltip(charts)
    assert tooltip is not None
    shown = tooltip.x
    sign = -1 if shown.startswith("-") else 1
    *hours, minutes, secs = (int(part) for part in shown.removeprefix("-").split(":"))
    assert all(len(part) == 2 for part in shown.split(":")[1:])
    assert sign * (sum(hours) * 3600 + minutes * 60 + secs) == seconds


def test_every_chart_of_its_sync_group_along_the_same_x_axis_draws_the_hovered_step_until_the_pointer_leaves(
    charts: ScriptPage,
) -> None:
    """A panel syncs its charts, or not (`RenderContext.sync_group`): a chart of another panel, or none, follows no other."""
    df = _logged({1: set(range(11)), 2: set(range(0, 21, 2))}).assign(acc=lambda d: -d["loss"])
    by_step = LineChartSettings(column="acc", x_axis="step", sample=False)
    _plot(charts, "loss", _figure(LineChartSettings(column="loss", x_axis="step", sample=False), df, "train"))
    _plot(charts, "acc", _figure(by_step, df, "train"))
    _plot(
        charts, "by-loss", _figure(LineChartSettings(column="acc", x_axis="loss", sample=False), df, "train")
    )
    _plot(charts, "val", _figure(by_step, df, "val"))
    _plot(charts, "unsynced", _figure(by_step, df))

    charts.page.evaluate(_HOVER, ["loss", 6])

    cursors = dict(charts.page.evaluate(_CURSORS))
    assert set(cursors) == {"loss", "acc"}
    assert cursors["loss"]["at"] == pytest.approx(6, abs=0.1)
    assert cursors["acc"]["at"] == pytest.approx(6, abs=0.1)
    charts.page.evaluate(_LEAVE)
    assert charts.page.evaluate(_CURSORS) == []
    assert _tooltip(charts) is None


@pytest.mark.parametrize("side", ["left", "right"])
def test_the_tooltip_stays_in_the_window_beside_the_pointer(charts: ScriptPage, side: str) -> None:
    """Off the pointer's right, unless that is past the window's edge: then off its left."""
    width = charts.page.evaluate("() => innerWidth")
    df = _logged({1: set(range(21))})
    _plot(
        charts,
        "c1",
        _figure(LineChartSettings(column="loss", x_axis="step", sample=False), df),
        f"width: {width}px; height: 300px",
    )

    step = 1 if side == "left" else 20
    charts.page.evaluate(_HOVER, ["c1", step])

    box = charts.page.locator(".dl-line-tooltip").bounding_box()
    [(_, cursor)] = charts.page.evaluate(_CURSORS)
    assert box is not None
    assert box["x"] >= 0
    assert box["x"] + box["width"] <= width
    assert (box["x"] > cursor["left"]) is (side == "left")
