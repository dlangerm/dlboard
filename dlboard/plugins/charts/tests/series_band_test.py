"""The band chart: what it asks the panel for, and how it draws the bands the panel read."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

import pandas as pd
import pytest
from dash._utils import to_json
from pydantic import ValidationError

from dlboard import models
from dlboard.models import (
    RUN_NAME_COLUMN,
    SERIES_BAND_COLUMN_PREFIX,
    DataRequest,
    MetricColumn,
    SeriesBand,
    SeriesBandRequest,
)
from dlboard.plugins.charts._run_groups import group_slots
from dlboard.plugins.charts.series_band import Counted, SeriesBandChart, SeriesBandHover, SeriesBandSettings
from dlboard.serve import series_color

if TYPE_CHECKING:
    from dash.development.base_component import Component

from dlboard.serve._pages._experiment._panel_data import build_series_band_dataframe

_MEAN_WIDTH = 1.5


def _store(node: object) -> dict[str, Any] | None:
    """The data of the first `dcc.Store` under `node`: the figure a themed graph's colors are resolved from."""
    if isinstance(node, dict):
        component = cast("dict[str, Any]", node)
        if component.get("type") == "Store":
            return cast("dict[str, Any]", component["props"]["data"])
        return _store(cast("object", component.get("props", {}).get("children")))
    if isinstance(node, list):
        return next((found for child in cast("list[object]", node) if (found := _store(child))), None)
    return None


def _figure(chart: Component) -> dict[str, Any]:
    """The figure a chart sends the browser, in the store its colors are resolved from."""
    figure = _store(json.loads(cast("str", to_json(chart))))
    assert figure is not None
    return figure


def test_the_band_asks_the_panel_for_the_patterns_it_spreads_on_its_grid_in_the_groups_it_names() -> None:
    settings = SeriesBandSettings(metrics=["layer_*/grad_norm"], grid=16, runs=2, group_by=1, max_groups=5)

    # The spread is read in place of the metrics: none of them is read for it.
    assert SeriesBandChart.data_request(settings) == DataRequest(
        series=frozenset(
            {
                SeriesBandRequest(
                    patterns=frozenset({"layer_*/grad_norm"}), grid=16, runs=2, group_by=(1,), max_groups=5
                )
            }
        )
    )


def test_a_band_with_no_metrics_asks_for_nothing() -> None:
    assert SeriesBandChart.data_request(SeriesBandSettings()) == DataRequest()


@pytest.mark.parametrize(
    "kwargs", [{"grid": 1}, {"grid": 201}, {"runs": 0}, {"runs": 13}, {"group_by": -1}, {"max_groups": 25}]
)
def test_the_band_bounds_its_grid_its_runs_and_its_groups(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SeriesBandSettings(**kwargs)


def _drawn(settings: SeriesBandSettings, bands: list[SeriesBand]) -> dict[str, Any]:
    frame = build_series_band_dataframe(_request(settings), bands)
    return _figure(SeriesBandChart.render(settings, frame))


def _render(settings: SeriesBandSettings, bands: list[SeriesBand]) -> list[dict[str, Any]]:
    return _drawn(settings, bands)["data"]


def _hover(settings: SeriesBandSettings, bands: list[SeriesBand]) -> SeriesBandHover:
    """What the chart's tooltip is told (`series_band_tooltip.js`), as it reads it."""
    return SeriesBandHover.model_validate(cast("object", _drawn(settings, bands)["layout"]["meta"]))


def _request(settings: SeriesBandSettings) -> SeriesBandRequest:
    (request,) = SeriesBandChart.data_request(settings).series
    return request


def _flat(run: int, group: str = "", low: float = 1.0) -> SeriesBand:
    """A band at step 0 from `low` (its median too) to `low + 2`, its mean between."""
    return SeriesBand(models.RunId(run), group, 0, 2, low, low, low, low + 2, low + 2, low + 1, "a", "b")


def test_a_band_draws_a_median_between_its_quartiles_inside_its_extremes_per_run() -> None:
    traces = _render(
        SeriesBandSettings(metrics=["m*"], grid=8, runs=1),
        [
            SeriesBand(models.RunId(1), "", 0, 4, 1.0, 2.0, 3.0, 4.0, 5.0, 3.0, "a", "e"),
            SeriesBand(models.RunId(1), "", 2, 4, 0.5, 1.5, 2.5, 3.5, 4.5, 2.5, "a", "e"),
        ],
    )
    medians = [trace for trace in traces if trace["line"].get("width") == 2]

    assert len(traces) == 5  # the extremes, the quartiles and the median, for one run
    assert medians[0]["y"] == [3.0, 2.5]
    assert medians[0]["x"] == [0, 2]


def test_the_tooltip_is_told_each_steps_spread_and_the_keys_at_its_extremes_and_which_traces_draw_it() -> (
    None
):
    settings = SeriesBandSettings(metrics=["m*"], show_mean=True)
    hover = _hover(
        settings, [SeriesBand(models.RunId(1), "", 0, 4, 1.0, 2.0, 3.0, 4.0, 5.0, 3.5, "low<b>", "high")]
    )
    traces = _render(
        settings, [SeriesBand(models.RunId(1), "", 0, 4, 1.0, 2.0, 3.0, 4.0, 5.0, 3.5, "low<b>", "high")]
    )

    (line,) = hover.lines
    assert hover.title == "m*"
    assert (line.count, line.minimum, line.p25, line.median, line.p75, line.maximum) == (
        [4],
        [1],
        [2],
        [3],
        [4],
        [5],
    )
    assert line.mean == [3.5]
    # A key is the user's text, as it was logged: the script puts it in the page as text, never as markup.
    assert (line.minimum_key, line.maximum_key) == (["low<b>"], ["high"])
    assert traces[line.outer]["y"] == [1.0]
    assert traces[line.outer]["fill"] == traces[line.inner]["fill"] == "tonexty"
    assert traces[line.inner]["y"] == [2.0]
    assert [traces[stroke]["y"] for stroke in line.strokes] == [[3.0], [3.5]]  # the median, then the mean


def test_each_group_is_a_band_of_its_own_in_the_color_its_name_has_on_every_chart() -> None:
    traces = _render(
        SeriesBandSettings(metrics=["acc/#/*"], group_by=1),
        [_flat(models.RunId(1), "cat"), _flat(models.RunId(1), "dog", 5.0)],
    )
    medians = [trace for trace in traces if trace.get("name")]
    slots = group_slots(["cat", "dog"])

    assert [trace["name"] for trace in medians] == ["cat", "dog"]
    assert [trace["line"]["color"] for trace in medians] == [
        series_color(slots["cat"]),
        series_color(slots["dog"]),
    ]
    assert medians[0]["line"]["color"] != medians[1]["line"]["color"]
    assert [trace["y"] for trace in medians] == [[1.0], [5.0]]


def test_a_run_is_drawn_in_the_color_every_other_chart_draws_it_in() -> None:
    """The theme's own `series_color` for its run id, which the browser resolves; Plotly's palette never appears."""
    traces = _render(
        SeriesBandSettings(metrics=["m*"], runs=2), [_flat(models.RunId(3)), _flat(models.RunId(12))]
    )
    medians = [trace for trace in traces if trace.get("name")]

    assert [trace["line"]["color"] for trace in medians] == [series_color(3), series_color(12)]
    assert series_color(3) != series_color(12)


@pytest.mark.parametrize(
    ("runs", "groups", "outer", "inner"),
    [
        pytest.param(1, [""], 1, 2, id="a lone line, whole"),
        pytest.param(2, [""], 0, 1, id="a few lines, between their quartiles"),
        pytest.param(1, ["a", "b", "c", "d", "e"], 0, 0, id="many lines, their medians"),
    ],
)
def test_the_more_lines_the_fewer_bands_are_filled_at_the_opacity_the_tooltip_fills_them_at(
    runs: int, groups: list[str], outer: int, inner: int
) -> None:
    settings = SeriesBandSettings(metrics=["acc/#/*"], group_by=1, runs=runs)
    bands = [_flat(run, group) for run in range(1, runs + 1) for group in groups]
    traces, hover = _render(settings, bands), _hover(settings, bands)

    for line in hover.lines:
        assert traces[line.outer]["fillcolor"] == f"{line.color}/{outer * hover.fill_opacity}"
        assert traces[line.inner]["fillcolor"] == f"{line.color}/{inner * hover.fill_opacity}"
    assert hover.quartiles_at_rest == (inner != 0 or len(hover.lines) == 1)


def test_with_several_groups_the_groups_take_the_colors_and_the_runs_are_told_apart_by_their_dashes() -> None:
    settings = SeriesBandSettings(metrics=["acc/#/*"], group_by=1, runs=2)
    bands = [_flat(run, group) for run in (3, 12) for group in ("cat", "dog")]
    lines = {line.label: line for line in _hover(settings, bands).lines}
    legend = [trace for trace in _render(settings, bands) if trace.get("showlegend", True)]

    assert (
        lines["Run 3 · cat"].color
        == lines["Run 12 · cat"].color
        == series_color(group_slots(["cat", "dog"])["cat"])
    )
    assert lines["Run 3 · dog"].color != lines["Run 3 · cat"].color
    assert lines["Run 3 · cat"].dash != lines["Run 12 · cat"].dash
    # A group once, by its color; then each run by its dash, in a color of neither group's.
    assert [trace["name"] for trace in legend] == ["cat", "dog", "Run 3", "Run 12"]
    assert legend[2]["line"]["dash"] != legend[3]["line"]["dash"]
    assert cast("str", legend[2]["line"]["color"]) not in {line.color for line in lines.values()}


def test_every_color_the_figure_names_is_a_theme_variable_for_the_browser_to_resolve() -> None:
    figure = _drawn(SeriesBandSettings(metrics=["m*"], show_mean=True), [_flat(models.RunId(5))])

    colors: list[str] = []

    def collect(node: object, key: str = "") -> None:
        if isinstance(node, dict):
            for name, value in cast("dict[str, object]", node).items():
                collect(value, name)
        elif isinstance(node, list):
            for item in cast("list[object]", node):
                collect(item, key)
        elif isinstance(node, str) and key in {"color", "fillcolor", "gridcolor", "linecolor", "tickcolor"}:
            colors.append(node)

    collect(figure)
    assert colors
    assert all(color.startswith("var(--") for color in colors), colors


def test_the_mean_is_a_thinner_dotted_line_only_if_asked_for() -> None:
    plain = _render(SeriesBandSettings(metrics=["m*"]), [_flat(models.RunId(1))])
    with_mean = _render(SeriesBandSettings(metrics=["m*"], show_mean=True), [_flat(models.RunId(1))])

    assert not [trace for trace in plain if trace["line"].get("width") == _MEAN_WIDTH]
    (mean,) = [trace for trace in with_mean if trace["line"].get("width") == _MEAN_WIDTH]
    assert mean["y"] == [2.0]


def test_the_chart_is_titled_by_its_patterns_and_says_how_many_metrics_it_spreads() -> None:
    settings = SeriesBandSettings(metrics=["acc/#/*", "loss"], group_by=1)
    frame = build_series_band_dataframe(
        _request(settings),
        [SeriesBand(models.RunId(1), group, 0, 6, 1, 1, 1, 1, 1, 1, "a", "b") for group in ("cat", "dog")],
    )

    text = json.dumps(json.loads(cast("str", to_json(SeriesBandChart.render(settings, frame)))))

    assert '"acc/#/*, loss"' in text
    assert "12 metrics in 2 groups" in text


def test_a_band_with_nothing_read_says_so() -> None:
    frame = pd.DataFrame({MetricColumn.RUN_ID: [1], MetricColumn.STEP: [0]})

    shown = cast("str", to_json(SeriesBandChart.render(SeriesBandSettings(metrics=["m*"]), frame)))

    assert "Nothing logged for m*" in shown
    assert "Graph" not in shown


def test_a_band_column_is_named_by_what_it_asks_so_alike_charts_share_it() -> None:
    first = SeriesBandRequest(patterns=frozenset({"a*", "b"}), grid=8, runs=1)
    alike = SeriesBandRequest(patterns=frozenset({"b", "a*"}), grid=8, runs=1)
    other = SeriesBandRequest(patterns=frozenset({"a*", "b"}), grid=16, runs=1)

    assert first.column == alike.column != other.column
    assert first.column.startswith(SERIES_BAND_COLUMN_PREFIX)


@pytest.mark.parametrize("every_value", [True, False], ids=["every-value", "metrics"])
@pytest.mark.parametrize("runs", [1, 2, 5, 12])
def test_lines_of_every_value_each_have_one_at_their_lowest_and_highest_however_many(
    runs: int, *, every_value: bool
) -> None:
    """A spike is in nothing else that is drawn, so it must not wait for a hover: a lone line's band shows it."""
    settings = SeriesBandSettings(metrics=["system/cpu/*"], every_value=every_value, runs=12)
    bands = [_flat(run, low=run) for run in range(runs)]
    traces, hover = _render(settings, bands), _hover(settings, bands)

    thin = {
        (trace["y"][0], trace["line"]["color"].split("/")[0])
        for trace in traces
        if trace["line"]["width"] == 1
    }
    drawn = every_value and runs > 1
    assert thin == (
        {(y, line.color) for line in hover.lines for y in (*line.minimum, *line.maximum)} if drawn else set()
    )
    # They fade with their line's median while another is hovered.
    assert {len(line.strokes) for line in hover.lines} == {3 if drawn else 1}
    assert hover.counted is (Counted.VALUES if every_value else Counted.METRICS)


def test_a_run_of_one_step_is_a_dot_where_a_line_would_be_nothing() -> None:
    traces = _render(SeriesBandSettings(metrics=["m*"]), [_flat(models.RunId(1))])

    assert [trace["mode"] for trace in traces if trace.get("name")] == ["markers"]


def test_a_chart_of_every_value_says_how_many_and_names_the_runs_it_leaves_out() -> None:
    settings = SeriesBandSettings(metrics=["loss"], every_value=True, runs=2)
    bands = [
        _flat(models.RunId(1)),
        _flat(models.RunId(1))._replace(step=1),
        SeriesBand.unread(models.RunId(2), "", 0),
    ]
    frame = build_series_band_dataframe(_request(settings), bands)
    frame[RUN_NAME_COLUMN] = frame[MetricColumn.RUN_ID].map({1: "drawn", 2: "left out"})

    drawn = str(SeriesBandChart.render(settings, frame))

    assert "4 values, a median line" in drawn
    assert "1 of 2 runs not drawn" in drawn
    assert "Show fewer runs to see the others: left out" in drawn
