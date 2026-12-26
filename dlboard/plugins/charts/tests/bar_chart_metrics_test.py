"""A bar chart of several metrics, or of every metric a pattern names: a group for each, a bar in it for each run (#972)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import dash_mantine_components as dmc
import pandas as pd
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from dlboard.conftest import find_all_props, props
from dlboard.models import ChartInstance, MetricReduction, left_out_column
from dlboard.plugins.charts.bar_chart import BarChart, BarChartSettings

if TYPE_CHECKING:
    from dash.development.base_component import Component


def _drawn(chart: dmc.Stack) -> tuple[str, dict[object, dict[str, float]]]:
    """The chart's x axis title, and its groups: each the runs' bars in it, by run id."""
    plot: Component = next(node for node in chart._traverse() if isinstance(node, dmc.BarChart))
    drawn = props(plot)
    rows: list[dict[str, Any]] = drawn["data"]
    key = drawn["dataKey"]
    return drawn["xAxisLabel"], {
        row[key]: {run: value for run, value in row.items() if run not in (key, "__x_axis_name__")}
        for row in rows
    }


@given(classes=st.sets(st.sampled_from(["cat", "dog", "eel", "10"]), min_size=1))
def test_a_pattern_draws_a_group_for_each_metric_it_names_by_what_its_wildcard_stood_for(
    classes: set[str],
) -> None:
    """One chart of every class's F1, where it took a chart each; a metric the pattern doesn't name isn't drawn."""
    frame = pd.DataFrame(
        [
            {"run_id": run_id, "step": 0, "loss": 9.0, **{f"test/f1/{name}": run_id / 10 for name in classes}}
            for run_id in (1, 2)
        ]
    )

    title, groups = _drawn(BarChart.render(BarChartSettings(metrics=["test/f1/*"], sort="none"), frame))

    assert title == "test/f1/*"
    assert groups == {name: {"1": 0.1, "2": 0.2} for name in classes}


def test_metrics_named_one_by_one_are_a_group_each_by_their_names() -> None:
    frame = pd.DataFrame({"run_id": [1], "step": [0], "acc": [0.9], "f1": [0.8]})

    title, groups = _drawn(BarChart.render(BarChartSettings(metrics=["acc", "f1"]), frame))

    assert title == "acc, f1"
    assert groups == {"acc": {"1": 0.9}, "f1": {"1": 0.8}}


@pytest.mark.parametrize("metrics", [["acc", "f1"], ["test/f1/*"]])
def test_a_chart_of_several_metrics_has_no_x_axis_to_group_them_by(metrics: list[str]) -> None:
    with pytest.raises(ValidationError, match="leave its x axis blank"):
        BarChartSettings(metrics=metrics, x_axis="lr")


def test_a_bar_chart_saved_with_its_one_column_loads_as_that_one_metric() -> None:
    saved = BarChartSettings.model_validate({"column": "loss", "x_axis": "lr"})

    assert saved == BarChartSettings(metrics=["loss"], x_axis="lr")


def test_a_pattern_is_read_as_the_metrics_it_names_and_the_x_axis_as_a_metric_or_hyperparameter() -> None:
    patterns = BarChart.data_request(BarChartSettings(metrics=["test/f1/*", "acc"], aggregation="max"))
    grouped = BarChart.data_request(BarChartSettings(metrics=["acc"], x_axis="lr"))

    assert (patterns.metrics, patterns.metric_patterns, patterns.hparams) == ({"acc"}, {"test/f1/*"}, set())
    assert patterns.reductions.default == MetricReduction.NEWEST_RUNS
    assert (grouped.metrics, grouped.metric_patterns, grouped.hparams) == ({"acc", "lr"}, set(), {"lr"})
    assert grouped.reductions.default == MetricReduction.LATEST


def test_a_page_drawn_by_epoch_leaves_a_chart_of_several_metrics_grouped_by_metric() -> None:
    BarChart.register(allow_override=True)
    chart = ChartInstance[Any, Any](chart_type=BarChart.name, parameters={"metrics": ["test/f1/*"]})

    assert chart.drawn_with([{"x_axis": "epoch"}]).parameters.get("x_axis", "") == ""


def _notes(chart: dmc.Stack) -> list[str]:
    """What a chart says under its plot."""
    return [found["children"] for found in find_all_props(chart, lambda found: found.get("c") == "orange")]


@pytest.mark.parametrize(
    ("max_bars", "drawn", "notes"),
    [
        pytest.param(6, {"1", "2", "3"}, [], id="all-that-fit"),
        pytest.param(5, {"2", "3"}, ["4 of 6 bars shown"], id="the-newest-runs-whole"),
        pytest.param(1, {"3"}, ["1 of 6 bars shown"], id="the-last-of-the-newest-alone"),
    ],
)
def test_a_bar_chart_draws_the_newest_runs_bars_up_to_its_limit_and_says_how_many(
    monkeypatch: pytest.MonkeyPatch, max_bars: int, drawn: set[str], notes: list[str]
) -> None:
    monkeypatch.setenv("DLBOARD_MAX_BARS", str(max_bars))
    frame = pd.DataFrame({"run_id": [1, 1, 2, 2, 3, 3], "epoch": [0.0, 1.0] * 3, "acc": 0.5})

    chart = BarChart.render(BarChartSettings(metrics=["acc"], x_axis="epoch", aggregation="mean"), frame)
    _, groups = _drawn(chart)

    assert set().union(*groups.values()) == drawn
    assert sum(len(bars) for bars in groups.values()) <= max_bars
    assert _notes(chart) == notes


@pytest.mark.parametrize(
    ("settings", "note"),
    [
        ({"metrics": ["acc"], "x_axis": "epoch"}, "1 of 2 runs not drawn"),
        ({"metrics": ["acc", "f1"]}, "1 of 4 bars not drawn"),
    ],
)
def test_a_bar_chart_names_the_runs_whose_values_were_not_read(settings: dict[str, Any], note: str) -> None:
    gap = float("nan")
    frame = pd.DataFrame(
        {
            "run_id": [1, 2],
            "epoch": [0.0, 0.0],
            "acc": [gap, 0.5],
            "f1": [0.4, 0.6],
            left_out_column("acc"): [1.0, gap],
        }
    )

    chart = BarChart.render(BarChartSettings(**settings, aggregation="mean"), frame)

    assert [said.partition(":")[0] for said in _notes(chart)] == [note]
