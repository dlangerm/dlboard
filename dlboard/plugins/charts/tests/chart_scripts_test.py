"""
The charts' small scripts: `bar_chart_tooltip.js`, `console_run_option.js`, `plotly_colors.js`, `themed_figure.js`,
`plotly_chart_step.js`, `step_window.js`, `step_slider_lock.js`, `image_series_page.js`, `image_series_scrub.js`,
`image_series_modal_picture.js`, `image_series_modal_overlay.js`, `table_chart_page.js`, `table_chart_view_picture.js` and
`table_chart_view_layers.js`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard.conftest import NO_UPDATE, dom_id
from dlboard.models import LayerKind
from dlboard.plugins.charts._layers import DrawnLayer
from dlboard.plugins.charts._plotly_colors import _PATH as _PLOTLY_COLORS_JS
from dlboard.plugins.charts._step_slider import _LOCK_JS, step_slider
from dlboard.plugins.charts._step_window import WINDOW_JS, LoadedSteps, WindowAsked
from dlboard.plugins.charts._themed_figure import _JS as _THEMED_FIGURE_JS
from dlboard.plugins.charts.bar_chart import _TOOLTIP_JS_PATH
from dlboard.plugins.charts.console import _RUN_OPTION_JS_PATH
from dlboard.plugins.charts.image_series import (
    _MODAL_OVERLAY_JS,
    _MODAL_PICTURE_JS,
    _SCRUB_JS,
    _GridLayout,
    _ImageSeriesData,
)
from dlboard.plugins.charts.plotly_chart import _PAGE_JS as _IMAGE_SERIES_PAGE_JS
from dlboard.plugins.charts.plotly_chart import _STEP_JS
from dlboard.plugins.charts.table_chart import _PAGE_JS as _TABLE_PAGE_JS
from dlboard.plugins.charts.table_chart import _VIEW_LAYERS_JS, _VIEW_PICTURE_JS, _ShownPicture

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

_ONE_PAGE = settings(max_examples=30, suppress_health_check=[HealthCheck.function_scoped_fixture])


@pytest.mark.parametrize(
    ("function", "args", "shown"),
    [
        ("barChartTooltipLabel", [5, [{"payload": {"__x_axis_name__": "step"}}]], "step: 5"),
        ("barChartTooltipLabel", [5, []], 5),
        ("barChartTooltipLabel", ["a", None], "a"),
        ("barChartValueTick", [0.123456], "0.1235"),
        ("barChartValueTick", [123456], "1.2e5"),
        ("barChartValueTick", [0.0001], "1.0e-4"),
        ("barChartValueTick", [0], "0"),
        ("barChartValueTick", ["n/a"], "n/a"),
    ],
)
def test_a_bar_charts_tooltip_and_ticks_say_what_they_show(
    script_page: ScriptPage, function: str, args: list[object], shown: object
) -> None:
    script_page.load(_TOOLTIP_JS_PATH)

    said = script_page.page.evaluate(
        "([name, args]) => window.dashMantineFunctions[name](...args)", [function, args]
    )

    assert said == shown


def test_a_consoles_run_is_picked_by_how_it_looks(script_page: ScriptPage) -> None:
    script_page.load_react()
    script_page.load(_RUN_OPTION_JS_PATH)

    drawn = script_page.page.evaluate(
        """(option) => {
            const host = document.createElement("div");
            ReactDOM.flushSync(() => ReactDOM.createRoot(host).render(window.dashMantineFunctions.consoleRunOption({ option })));
            return host.innerHTML;
        }""",
        {"label": "run 3", "swatch": "dl-swatch-3"},
    )

    assert drawn == '<span class="dl-swatch-3">run 3</span>'


_THEME = "document.documentElement.style.setProperty('--dl-series-3', '#ff0000');"


@pytest.mark.parametrize(
    ("node", "resolved"),
    [
        ({"line": {"color": "var(--dl-series-3)"}}, {"line": {"color": "rgb(255, 0, 0)"}}),
        ({"fillcolor": "var(--dl-series-3)/0.12"}, {"fillcolor": "rgba(255, 0, 0, 0.12)"}),
        ({"colorway": ["var(--dl-series-3)", "#000"]}, {"colorway": ["rgb(255, 0, 0)", "#000"]}),
        (
            {"hovertext": "var(--dl-series-3)"},
            {"hovertext": "var(--dl-series-3)"},
        ),  # a metric named so, not a colour
        (
            [{"marker": {"color": "var(--dl-series-3)", "size": 3}}],
            [{"marker": {"color": "rgb(255, 0, 0)", "size": 3}}],
        ),
    ],
)
def test_a_figures_colours_are_the_ones_the_theme_gives_its_variables(
    script_page: ScriptPage, node: object, resolved: object
) -> None:
    script_page.page.evaluate(_THEME)
    script_page.load(_PLOTLY_COLORS_JS)

    assert script_page.page.evaluate("(node) => window.dlPlotlyColors.resolve(node)", node) == resolved


def test_a_themed_figure_is_drawn_again_in_a_new_colour_scheme(script_page: ScriptPage) -> None:
    page = script_page.page
    graph = {"instance": "i1", "type": "themed-graph"}
    page.evaluate(_THEME)
    page.evaluate(
        """(id) => {
            document.body.innerHTML = '<div><div class="js-plotly-plot"></div></div>';
            document.body.firstChild.id = id;
            window.dlRedrawn = [];
            window.Plotly = { react: (_graph, figure) => window.dlRedrawn.push(figure.data) };
        }""",
        dom_id(graph),
    )
    page.evaluate(
        "(id) => { window.dash_clientside.callback_context.outputs_list = { id, property: 'figure' }; }",
        graph,
    )
    script_page.load(_PLOTLY_COLORS_JS)
    figure = {"data": [{"line": {"color": "var(--dl-series-3)"}}], "layout": {"title": "loss"}}

    drawn = script_page.call(_THEMED_FIGURE_JS.source, figure)
    page.evaluate("document.documentElement.style.setProperty('--dl-series-3', '#0000ff')")
    page.evaluate("document.documentElement.setAttribute('data-mantine-color-scheme', 'dark')")
    page.wait_for_function("window.dlRedrawn.length === 1")

    assert drawn == {"data": [{"line": {"color": "rgb(255, 0, 0)"}}], "layout": {"title": "loss"}}
    assert page.evaluate("window.dlRedrawn") == [[{"line": {"color": "rgb(0, 0, 255)"}}]]


@_ONE_PAGE
@given(
    step=st.none() | st.integers(0, 30), window=st.none() | st.tuples(st.integers(0, 15), st.integers(0, 15))
)
def test_a_step_outside_the_window_a_chart_has_asks_for_the_next(
    script_page: ScriptPage, step: int | None, window: tuple[int, int] | None
) -> None:
    loaded = LoadedSteps(first=min(window), last=max(window), runs={}) if window else None

    asked = script_page.call(WINDOW_JS.source, step, loaded and loaded.model_dump(include={"first", "last"}))

    outside = step is not None and loaded is not None and not loaded.first <= step <= loaded.last
    assert (WindowAsked.model_validate(asked).step if outside else asked) == (step if outside else NO_UPDATE)


@pytest.mark.parametrize(("value", "shown"), [(3, 3), (0, 0), (None, NO_UPDATE)])
def test_a_plotly_chart_shows_its_sliders_step(
    script_page: ScriptPage, value: int | None, shown: object
) -> None:
    assert script_page.call(_STEP_JS.source, value) == shown


_SLIDERS = [step_slider("line", "a"), step_slider("image", "b"), step_slider("image", "c")]
_MARKS = [[{"value": s} for s in steps] for steps in ([0, 10, 20], [5, 15], [12, 30])]


def _lay_out_sliders(script_page: ScriptPage, *, synced: bool = True) -> None:
    script_page.page.evaluate(
        """([ids, synced]) => {
            const panel = document.createElement("div");
            if (synced) panel.setAttribute("data-dl-panel-sync", "");
            for (const id of ids) {
                const slider = document.createElement("div");
                slider.id = id;
                panel.append(slider);
            }
            document.body.replaceChildren(panel);
        }""",
        [[dom_id(s) for s in _SLIDERS], synced],
    )


def _sliders_changed(script_page: ScriptPage, values: list[int], *changed: int) -> list[tuple[str, int]]:
    """The sliders the lock moves, and where to, when Dash calls it once for all of `changed`, named after the first."""
    before = len(script_page.set_props)
    fired = {f"{dom_id(_SLIDERS[index])}.value": values[index] for index in changed}
    assert script_page.call(_LOCK_JS.source, values, _SLIDERS, _MARKS, triggered=fired) == NO_UPDATE
    instances = {dom_id(slider): str(slider["instance"]) for slider in _SLIDERS}
    return [
        (instances[dom_id(cast("dict[str, str]", slider))], cast("int", props["value"]))
        for slider, props in script_page.set_props[before:]
    ]


@pytest.mark.parametrize(
    ("dragged_to", "synced", "moved"),
    [
        (20, True, [("b", 15), ("c", 12)]),
        (10, True, [("c", 12)]),  # b is there already, and c has nothing yet at 10: its first
        (20, False, []),
    ],
)
def test_a_synced_panels_sliders_follow_the_one_dragged_and_do_not_echo_back(
    script_page: ScriptPage, dragged_to: int, synced: bool, moved: list[tuple[str, int]]
) -> None:
    _lay_out_sliders(script_page, synced=synced)
    assert _sliders_changed(script_page, [dragged_to, 5, 30], 0) == moved

    # Each slider moved says so in turn, as Dash calls this for it: none of them moves the others on.
    after = [dragged_to, dict(moved).get("b", 5), dict(moved).get("c", 30)]
    for instance, _ in moved:
        assert _sliders_changed(script_page, after, "abc".index(instance)) == []


@pytest.mark.parametrize("changed", [(1, 2, 0), (0, 1, 2), (1, 0, 2)])
def test_a_slider_moved_again_before_its_followers_are_heard_still_moves_them(
    script_page: ScriptPage, changed: tuple[int, ...]
) -> None:
    """Dash makes one call for them all, named after whichever is first (#1071)."""
    _lay_out_sliders(script_page)
    assert _sliders_changed(script_page, [10, 15, 30], 0) == [("b", 5), ("c", 12)]

    assert _sliders_changed(script_page, [20, 5, 12], *changed) == [("b", 15)]
    assert _sliders_changed(script_page, [20, 15, 12], 1) == []


def test_a_follower_moved_before_it_is_heard_can_later_be_moved_to_where_it_was_put(
    script_page: ScriptPage,
) -> None:
    _lay_out_sliders(script_page)
    assert _sliders_changed(script_page, [10, 15, 30], 0) == [("b", 5), ("c", 12)]
    # b is moved on to 15, where the others fit already.
    assert _sliders_changed(script_page, [10, 15, 12], 1, 2) == []

    assert _sliders_changed(script_page, [10, 5, 12], 1) == [("a", 0)]


@pytest.mark.parametrize(("pager", "shown"), [(1, [{}, {"display": "none"}]), (2, [{"display": "none"}, {}])])
def test_a_pager_shows_its_page_alone(
    script_page: ScriptPage, pager: int, shown: list[dict[str, str]]
) -> None:
    assert script_page.call(_IMAGE_SERIES_PAGE_JS.source, pager, [{"page": 0}, {"page": 1}]) == shown


_VIEWER = """(instance) => {
    window.dlViewerCalls = [];
    const record = (name) => (...args) => window.dlViewerCalls.push([name, ...args]);
    window.dlPictureViewer = { open: record("open"), show: record("show"), close: record("close"), drawLayers: record("drawLayers") };
    window.dlImageSeriesGrid = { draw: record("draw") };
    window.dash_clientside.callback_context.inputs_list = [{ id: { type: "x", instance }, property: "value" }];
}"""
_LAYER = DrawnLayer(url="/m.json", kind=LayerKind.SHAPES, layer="boxes")
_DATA = _ImageSeriesData(
    per_run_steps={"r": [3]},
    per_run_urls={"r": {"3": "/p.png"}},
    overlays={"/p.png": [_LAYER]},
    per_run_names={"r": "r"},
    per_run_swatches={"r": "dl-run-0"},
    x_axis="step",
    grid=_GridLayout(
        runs=["r"],
        page_size=1,
        columns=1,
        height=100,
        native_size=False,
        layered=True,
        tagged=False,
        thumbnail_query="",
    ),
).model_dump(mode="json")
_PICTURE = _ShownPicture(
    href="/p.png", layers=[_LAYER], title="p", run="r", swatch="dl-run-0", step=3, tags={}
).model_dump(mode="json")


@pytest.mark.parametrize(
    ("script", "args", "returned", "called"),
    [
        (_SCRUB_JS.source, [3, 2, _DATA], "3", [["draw", "i1", _DATA, 3, 2]]),
        (_SCRUB_JS.source, [3, 2, None], NO_UPDATE, []),
        (_MODAL_PICTURE_JS.source, [True, "r", 3, _DATA], NO_UPDATE, [["open", "i1", _DATA, "r", 3]]),
        (_MODAL_PICTURE_JS.source, [False, "r", 3, _DATA], NO_UPDATE, [["close", "i1"]]),
        (_MODAL_PICTURE_JS.source, [True, None, 3, _DATA], NO_UPDATE, [["close", "i1"]]),
        (
            _MODAL_OVERLAY_JS.source,
            ["/p.png", _DATA],
            NO_UPDATE,
            [["drawLayers", "i1", "/p.png", [_LAYER.model_dump(mode="json")]]],
        ),
        (_MODAL_OVERLAY_JS.source, ["/q.png", _DATA], NO_UPDATE, [["drawLayers", "i1", "/q.png", []]]),
        (_MODAL_OVERLAY_JS.source, [None, _DATA], NO_UPDATE, []),
        (_VIEW_PICTURE_JS.source, [True, _PICTURE], NO_UPDATE, [["show", "i1", _PICTURE]]),
        (_VIEW_PICTURE_JS.source, [False, _PICTURE], NO_UPDATE, [["close", "i1"]]),
        (
            _VIEW_LAYERS_JS.source,
            ["/p.png", _PICTURE],
            NO_UPDATE,
            [["drawLayers", "i1", "/p.png", [_LAYER.model_dump(mode="json")]]],
        ),
        (_VIEW_LAYERS_JS.source, ["/q.png", _PICTURE], NO_UPDATE, []),  # another picture than the one clicked
    ],
    ids=[
        "scrub",
        "scrub-no-data",
        "modal-open",
        "modal-closed",
        "modal-no-run",
        "modal-layers",
        "modal-no-layers",
        "modal-no-picture",
        "table-open",
        "table-closed",
        "table-layers",
        "table-other-picture",
    ],
)
def test_a_pictures_callbacks_hand_the_viewer_and_grid_what_to_draw(
    script_page: ScriptPage, script: str, args: list[object], returned: object, called: list[list[object]]
) -> None:
    script_page.page.evaluate(_VIEWER, "i1")

    assert script_page.call(script, *args) == returned
    assert script_page.page.evaluate("window.dlViewerCalls") == called


def test_a_table_drawn_again_goes_back_to_the_page_it_was_on(script_page: ScriptPage) -> None:
    grid = {"type": "table-grid", "instance": "i1"}

    assert script_page.call(_TABLE_PAGE_JS.source, {"currentPage": 0}, grid) == NO_UPDATE
    assert script_page.call(_TABLE_PAGE_JS.source, {"currentPage": 3}, grid) == NO_UPDATE  # turned to page 3
    assert script_page.call(_TABLE_PAGE_JS.source, None, grid) == NO_UPDATE  # a live update draws it again
    assert script_page.call(_TABLE_PAGE_JS.source, {"currentPage": 0}, grid) == 3  # back to page 3
    assert script_page.call(_TABLE_PAGE_JS.source, {"currentPage": 1}, grid) == NO_UPDATE  # turned on: kept
    assert (
        script_page.call(_TABLE_PAGE_JS.source, {"currentPage": 1}, {**grid, "instance": "i2"}) == NO_UPDATE
    )
