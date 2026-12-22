"""What draws a run's logged output and figures: `console.js`, `plotly_chart.js` and `line_chart_tooltip.js`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard.conftest import NO_UPDATE, SCRIPT_ORIGIN
from dlboard.plugins.charts import console as console_chart
from dlboard.plugins.charts._plotly_colors import _PATH as _PLOTLY_COLORS_JS
from dlboard.plugins.charts.console import _JS as _CONSOLE_JS
from dlboard.plugins.charts.line_chart import _TOOLTIP_JS_PATH
from dlboard.plugins.charts.plotly_chart import _FIGURES_JS, _Figures

if TYPE_CHECKING:
    from playwright.sync_api import Page
    from pydantic import JsonValue

    from dlboard.conftest import ScriptPage

_ONE_PAGE = settings(max_examples=40, suppress_health_check=[HealthCheck.function_scoped_fixture])


def _outputs(page: Page, outputs: object) -> None:
    """What Dash says the callback about to be called sets (`callback_context.outputs_list`)."""
    page.evaluate("(outputs) => { window.dash_clientside.callback_context.outputs_list = outputs; }", outputs)


_CONSOLE = """(order) => {
    document.body.innerHTML = `
        <span class="dl-console-position" data-dl-instance="k1"></span>
        <div class="dl-console" data-dl-instance="k1" data-dl-order="${order}" style="height: 180px; width: 600px"></div>`;
}"""
_ROWS = """() => [...document.querySelectorAll(".dl-console-window > div")].map((row) => [
    row.className,
    row.textContent,
    [...row.querySelectorAll("span[class^=dl-ansi], span[class^=dl-console-]")].map((span) => span.className),
])"""


@pytest.fixture
def console(script_page: ScriptPage) -> ScriptPage:
    """A console chart's element, oldest line first, and its stylesheet: one row a line, as tall as `console.js` says."""
    script_page.page.add_style_tag(path=Path(console_chart.__file__).with_name("console.css"))
    script_page.page.evaluate(_CONSOLE, "oldest_first")
    _outputs(
        script_page.page, {"id": {"type": "dl-console-lines", "instance": "k1"}, "property": "data-dl-drawn"}
    )
    return script_page


def _shown(name: str, **tags: object) -> dict[str, object]:
    return {
        "url": f"{SCRIPT_ORIGIN}/files/{name}",
        "step": 2,
        "first_step": 1,
        "last_step": 3,
        "tags": tags,
        "way": None,
    }


_CHUNK = (
    "\x1b[31mred\x1b[0m plain\nprogress 10%\rprogress 100%\n"
    '{"event": "hi", "level": "info", "timestamp": "t0", "k": 1}\n'
)


def test_a_chunk_is_drawn_as_a_terminal_leaves_it_between_what_the_client_said_of_it(
    console: ScriptPage,
) -> None:
    console.serve("files", {"chunk": _CHUNK})

    drawn = console.call(_CONSOLE_JS.source, _shown("chunk", dropped_chars=5, capped=True), None)

    assert drawn == f"{SCRIPT_ORIGIN}/files/chunk "
    assert console.page.text_content(".dl-console-position") == "Chunk 2 of 3"
    assert console.page.evaluate(_ROWS) == [
        ["dl-console-line dl-console-notice", "5 characters were dropped before this", []],
        ["dl-console-line", "red plain", ["dl-ansi-fg-1"]],
        ["dl-console-line", "progress 100%", []],
        [
            "dl-console-line dl-console-json dl-console-info",
            "t0 INFO hi k=1",
            ["dl-console-time", "dl-console-level", "dl-console-message", "dl-console-rest"],
        ],
        [
            "dl-console-line dl-console-notice",
            "The run's capture limit was reached here; nothing later is kept",
            [],
        ],
    ]


@pytest.mark.parametrize(
    ("order", "needle", "lines"),
    [
        ("oldest_first", " RED ", ["red plain"]),  # by what is shown: not by its escapes, and ignoring case
        ("oldest_first", "31m", []),
        ("newest_first", "", ["t0 INFO hi k=1", "progress 100%", "red plain"]),
    ],
)
def test_the_filter_and_the_order_say_which_lines_and_which_first(
    console: ScriptPage, order: str, needle: str, lines: list[str]
) -> None:
    console.serve("files", {"chunk": _CHUNK})
    console.page.evaluate(_CONSOLE, order)

    console.call(_CONSOLE_JS.source, _shown("chunk"), needle)

    assert [text for _, text, _ in console.page.evaluate(_ROWS)] == lines


def test_a_chunk_that_does_not_load_says_so_and_none_draws_nothing(console: ScriptPage) -> None:
    console.serve("files", {})

    assert console.call(_CONSOLE_JS.source, None, "") == NO_UPDATE
    console.call(_CONSOLE_JS.source, _shown("gone"), "")

    assert console.page.evaluate(_ROWS) == [
        ["dl-console-line dl-console-notice", f"Error: 404 fetching {SCRIPT_ORIGIN}/files/gone", []]
    ]


def test_only_the_rows_in_view_are_drawn_and_a_long_line_wraps_onto_rows_of_its_own(
    console: ScriptPage,
) -> None:
    page = console.page
    console.serve("files", {"long": "".join(f"line {i}\n" for i in range(2000)) + "x" * 1000 + "\n"})

    console.call(_CONSOLE_JS.source, _shown("long"), "")
    drawn = len(page.evaluate(_ROWS))
    page.evaluate(
        "() => { const root = document.querySelector('.dl-console'); root.scrollTop = root.scrollHeight; }"
    )
    page.wait_for_function(
        "document.querySelector('.dl-console-window').lastChild.textContent.startsWith('x')"
    )

    assert drawn < 100
    wrapped = [text for _, text, _ in page.evaluate(_ROWS) if text.startswith("x")]
    assert len(wrapped) > 1
    assert "".join(wrapped) == "x" * 1000


_TEXT = st.text(alphabet="ab ;m[", max_size=4)
_ESCAPES = st.sampled_from(
    ["\x1b[31m", "\x1b[0m", "\x1b[2K", "\x1b[1;38;5;200m", "\x1b]0;title\x07", "\x1b]8;;u\x1b\\", "\x1bM"]
)


@_ONE_PAGE
@given(parts=st.lists(st.tuples(_TEXT, _ESCAPES), max_size=4), last=_TEXT)
def test_a_lines_text_is_what_is_left_of_it_without_its_escapes(
    console: ScriptPage, parts: list[tuple[str, str]], last: str
) -> None:
    console.call(_CONSOLE_JS.source, None, "")  # made by its first call

    plain = console.page.evaluate(
        "(line) => window.dlConsole.plain(line)", "".join(t + e for t, e in parts) + last
    )

    assert plain == "".join(text for text, _ in parts) + last


_FIGURE = {
    "data": [{"name": "t", "y": [1]}],
    "layout": {"width": 300, "height": 200, "title": "own", "map": {"style": "theirs"}},
}


_RUN = {"swatch": "dl-swatch", "color": "#123456", "dash": "dot"}


def _payload(
    runs: dict[str, dict[str, str]], each_run: dict[str, object] | None = None, **fields: object
) -> dict[str, object]:
    """What a chart draws `runs` from, each its figures' URLs by step (and `each_run`'s fields), with `fields`."""
    figures = _Figures.model_validate(
        {
            "runs": {
                run: {**_RUN, "name": f"run {run}", "urls": urls, **(each_run or {})}
                for run, urls in runs.items()
            },
            "order": [int(run) for run in runs],
            "steps": sorted({int(step) for urls in runs.values() for step in urls}),
            "theme": None,
            "keep_view": False,
            **fields,
        }
    )
    return figures.model_dump(mode="json")


@pytest.fixture
def plotly(script_page: ScriptPage) -> ScriptPage:
    """The page with the theme's colours in, as a Plotly chart's page has them."""
    script_page.load(_PLOTLY_COLORS_JS)
    return script_page


def _figures(
    page: ScriptPage, runs: list[str], step: int, payload: dict[str, object]
) -> list[dict[str, object]]:
    _outputs(
        page.page, [{"id": {"type": "plotly-chart-graph", "instance": "p1", "run": run}} for run in runs]
    )
    figures = page.call(_FIGURES_JS.source, step, payload)
    assert isinstance(figures, list)
    return figures


@pytest.mark.parametrize(("keep_view", "uirevision"), [(False, "5"), (True, "dlboard")])
def test_each_run_draws_its_figure_at_its_latest_step_in_the_charts_size_and_on_maps_the_page_may_load(
    plotly: ScriptPage, keep_view: bool, uirevision: str
) -> None:
    files: dict[str, object] = {name: {**_FIGURE, "data": [{"name": name}]} for name in ("a0", "a4", "b7")}
    plotly.serve("files", files)
    payload = _payload(
        {
            "1": {"0": f"{SCRIPT_ORIGIN}/files/a0", "4": f"{SCRIPT_ORIGIN}/files/a4"},
            "2": {"7": f"{SCRIPT_ORIGIN}/files/b7"},
        }
    )

    figures = _figures(plotly, ["1", "2"], 5, {**payload, "keep_view": keep_view})

    layout = {"title": "own", "map": {"style": "white-bg"}, "autosize": True, "uirevision": uirevision}
    assert figures == [
        {"data": [{"name": "a4"}], "layout": layout},
        {"data": [{"name": "b7"}], "layout": layout},  # its first, before it logged one
    ]


def test_a_combined_figure_names_and_colours_each_runs_traces_as_the_runs(plotly: ScriptPage) -> None:
    plotly.serve("files", {"a": _FIGURE, "b": {"data": [{"name": "t", "line": {"color": "#ff0000"}}]}})
    payload = _payload({"1": {"0": f"{SCRIPT_ORIGIN}/files/a"}, "2": {"0": f"{SCRIPT_ORIGIN}/files/b"}})

    [figure] = _figures(plotly, ["combined"], 0, payload)

    assert figure["data"] == [
        {
            "name": "run 1 · t",
            "y": [1],
            "legendgroup": "run-1",
            "line": {"color": "#123456", "dash": "dot"},
            "marker": {"color": "#123456"},
        },
        {
            "name": "run 2 · t",
            "legendgroup": "run-2",
            "line": {"color": "#ff0000", "dash": "dot"},
            "marker": {"color": "#123456"},
        },
    ]


def test_a_template_is_filled_with_each_steps_data_and_the_runs_metrics_where_its_bindings_say(
    plotly: ScriptPage,
) -> None:
    template: dict[str, object] = {
        "data": [{"type": "scatter", "x": [], "marker": {"size": 3}}, {"type": "bar", "y": [9]}],
        "layout": {},
        "dlboard_bindings": {
            "0": {"x": "xs", "marker.color": {"metric": "loss"}, "customdata": {"metric": "step"}}
        },
    }
    plotly.serve("files", {"t": template, "d1": {"columns": {"xs": [1, 2]}}, "d3": {"columns": {"xs": [3]}}})
    run = {"1": f"{SCRIPT_ORIGIN}/files/d1", "3": f"{SCRIPT_ORIGIN}/files/d3"}
    payload = _payload(
        {"1": run},
        {"metric_steps": [1, 2, 3], "metrics": {"loss": [0.5, 0.4, 0.3]}},
        template=f"{SCRIPT_ORIGIN}/files/t",
        data_steps="accumulate",
    )

    [figure] = _figures(plotly, ["1"], 3, payload)

    assert figure["data"] == [
        {"type": "scatter", "x": [1, 2, 3], "marker": {"size": 3, "color": [0.5, 0.3]}, "customdata": [1, 3]},
        {"type": "bar", "y": [9]},
    ]


def test_a_figure_that_does_not_load_says_so_and_the_steps_beside_are_fetched_ahead(
    plotly: ScriptPage,
) -> None:
    asked = plotly.serve("files", {"a0": _FIGURE, "a9": _FIGURE})
    payload = _payload(
        {
            "1": {
                "0": f"{SCRIPT_ORIGIN}/files/a0",
                "5": f"{SCRIPT_ORIGIN}/files/a5",
                "9": f"{SCRIPT_ORIGIN}/files/a9",
            }
        }
    )

    # Answered, so in `asked`: the steps beside are fetched ahead, after the figure is drawn.
    with (
        plotly.page.expect_response(f"{SCRIPT_ORIGIN}/files/a0"),
        plotly.page.expect_response(f"{SCRIPT_ORIGIN}/files/a9"),
    ):
        [figure] = _figures(plotly, ["1"], 5, payload)

    assert "This figure could not be loaded." in json.dumps(figure)
    assert sorted(asked) == ["a0", "a5", "a9"]
    assert plotly.call(_FIGURES_JS.source, None, payload) == NO_UPDATE


@pytest.fixture
def tooltip(script_page: ScriptPage) -> ScriptPage:
    script_page.load_react()
    script_page.load(_TOOLTIP_JS_PATH)
    return script_page


@_ONE_PAGE
@given(seconds=st.integers(-3 * 86400, 3 * 86400))
def test_an_elapsed_time_reads_back_as_the_seconds_it_is(tooltip: ScriptPage, seconds: int) -> None:
    shown: str = tooltip.page.evaluate("(s) => window.dashMantineFunctions.lineChartTimeTick(s)", seconds)

    sign = -1 if shown.startswith("-") else 1
    *hours, minutes, secs = (int(part) for part in shown.removeprefix("-").split(":"))
    assert all(len(part) == 2 for part in shown.split(":")[1:])
    assert sign * (sum(hours) * 3600 + minutes * 60 + secs) == seconds


@pytest.mark.parametrize(
    ("value", "tick"),
    [(0.30000000000000004, "0.3"), (123456, "1.2e5"), (0.0001, "1.0e-4"), (0, "0"), ("n/a", "n/a")],
)
def test_a_y_tick_is_short(tooltip: ScriptPage, value: object, tick: str) -> None:
    assert tooltip.page.evaluate("(v) => window.dashMantineFunctions.lineChartValueTick(v)", value) == tick


_RENDER_TOOLTIP = """([rows, hovered, props]) => {
    window.dash_component_api = { getLayout: (id) => id.instance === "c1" ? { props: { data: rows } } : undefined };
    const host = document.createElement("div");
    document.body.replaceChildren(host);
    const formatter = (x) => `x=${x}`;
    const payload = [{ payload: rows[hovered] }];
    const tip = window.dashMantineFunctions.lineChartTooltip({ ...props, payload, labelFormatter: formatter });
    ReactDOM.flushSync(() => ReactDOM.createRoot(host).render(tip));
    return [...host.querySelectorAll(".dl-chart-tooltip > div")].map((row) => row.textContent);
}"""


def _tooltip_props(runs: int) -> dict[str, JsonValue]:
    return {
        "active": True,
        "series": [{"name": f"{i}", "label": f"run {i}", "color": "#000"} for i in range(runs)],
        "xAxisName": "step",
        "chartTitle": "loss",
        "chartId": {"type": "line-chart", "instance": "c1"},
    }


def test_the_tooltip_lists_every_runs_nearest_value_highest_first_and_says_how_many_more(
    tooltip: ScriptPage,
) -> None:
    props = _tooltip_props(12)
    odd, even = ({f"{i}": i / 100 for i in range(first, 12, 2)} for first in (1, 0))
    rows = [{"step": 8, **even}, {"step": 10, **odd, "11__raw": 0.5}, {"step": 13, **even}]

    shown = tooltip.page.evaluate(_RENDER_TOOLTIP, [rows, 1, props])

    assert shown[:4] == ["loss", "stepx=10", "run 110.11 (0.5)", "run 10@ x=80.1"]
    assert len(shown) == 2 + 10 + 1
    assert shown[-1] == "+2 more"
    assert tooltip.page.evaluate(_RENDER_TOOLTIP, [rows, 1, {**props, "active": False}]) == []


def test_a_tooltip_open_over_a_chart_a_live_update_took_away_lists_no_run(tooltip: ScriptPage) -> None:
    gone = _tooltip_props(1) | {"chartId": {"type": "line-chart", "instance": "gone"}}

    assert tooltip.page.evaluate(_RENDER_TOOLTIP, [[{"step": 1, "0": 1.0}], 0, gone]) == ["loss", "stepx=1"]


@_ONE_PAGE
@given(
    logged=st.dictionaries(st.integers(0, 3), st.sets(st.integers(0, 20), min_size=1), min_size=1),
    times=st.booleans(),
    data=st.data(),
)
def test_the_tooltip_names_each_runs_nearest_value_where_it_logged_and_none_past_its_last(
    tooltip: ScriptPage, logged: dict[int, set[int]], times: bool, data: st.DataObject
) -> None:
    """
    The earlier on a tie, whether x is a number or a time. Each value is `10 * step + run`: it says where it
    came from.
    """
    x = {at: f"2026-01-01T00:{at:02}:00+00:00" if times else at for at in range(21)}
    steps = sorted({step for own in logged.values() for step in own})
    rows = [
        {"step": x[at], **{f"{run}": 10 * at + run for run in logged if at in logged[run]}} for at in steps
    ]
    hovered = data.draw(st.sampled_from(steps))

    shown: list[str] = tooltip.page.evaluate(_RENDER_TOOLTIP, [rows, steps.index(hovered), _tooltip_props(4)])

    nearest = {
        run: min(own, key=lambda at: (abs(at - hovered), at))
        for run, own in logged.items()
        if min(own) <= hovered <= max(own)
    }
    assert sorted(shown[2:]) == sorted(
        f"run {run}{'' if at == hovered else f'@ x={x[at]}'}{10 * at + run}" for run, at in nearest.items()
    )


@pytest.mark.parametrize(
    ("hovered", "says"),
    [
        (0, ["stepx=0 to x=7", "run 1@ x=01", "run 00.1 to 0.9"]),
        (1, ["stepx=0 to x=7", "run 1@ x=71.5", "run 00.1 to 0.9"]),
        (3, ["stepx=8 to x=15", "run 1@ x=71.5", "run 00.2 to 0.8"]),
        (4, ["stepx=16", "run 1@ x=71.5", "run 00.5"]),
    ],
)
def test_either_end_of_a_slice_names_the_values_in_it_and_the_header_its_steps(
    tooltip: ScriptPage, hovered: int, says: list[str]
) -> None:
    """
    Neither its lowest value nor its highest was logged at the step it is drawn at; a short run's value was,
    at its own.
    """
    rows = [
        {"step": 0, "0": 0.1, "1": 1.0},
        {"step": 7, "0": 0.9, "0__slice": 1, "1": 1.5},
        {"step": 8, "0": 0.2},
        {"step": 15, "0": 0.8, "0__slice": 1},
        {"step": 16, "0": 0.5},
        {"step": 40, "1": 2.0},
    ]

    shown: list[str] = tooltip.page.evaluate(_RENDER_TOOLTIP, [rows, hovered, _tooltip_props(2)])

    assert shown[1:] == says


def test_a_smoothed_slice_is_named_by_its_one_value_beside_all_it_logged(tooltip: ScriptPage) -> None:
    rows = [{"step": 7, "0": 0.42, "0__low": 0.1, "0__raw": 0.9}]

    assert tooltip.page.evaluate(_RENDER_TOOLTIP, [rows, 0, _tooltip_props(1)])[2:] == [
        "run 00.42 (0.1 to 0.9)"
    ]
