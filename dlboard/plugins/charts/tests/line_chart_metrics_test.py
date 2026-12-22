"""A line chart of several metrics, or of every metric a pattern names: a line for each run of each (#973)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import dash_mantine_components as dmc
import pandas as pd
import pytest
from pydantic import ValidationError

from dlboard.conftest import props
from dlboard.models import RUN_NAME_COLUMN, MetricReduction
from dlboard.plugins.charts._legend import Legend
from dlboard.plugins.charts.line_chart import LineChart, LineChartSettings
from dlboard.serve import SeriesDash, series_color, series_dash

if TYPE_CHECKING:
    from dash.development.base_component import Component


def _frame(metrics: list[str]) -> pd.DataFrame:
    """Two runs, "a" and "b", logging each of `metrics` at steps 0 and 1."""
    return pd.DataFrame(
        [
            {"run_id": run_id, RUN_NAME_COLUMN: name, "step": step, **dict.fromkeys(metrics, step + run_id)}
            for run_id, name in ((1, "a"), (2, "b"))
            for step in (0, 1)
        ]
    )


def _series(chart: dmc.Stack) -> list[tuple[str, str, str]]:
    """Each line's label, color and dash, as the chart draws it."""
    plot: Component = next(node for node in chart._traverse() if isinstance(node, dmc.LineChart))
    drawn: list[dict[str, Any]] = props(plot)["series"]
    return [(line["label"], line["color"], line["strokeDasharray"]) for line in drawn]


def _texts(chart: dmc.Stack) -> list[str]:
    return [str(node.children) for node in chart._traverse() if isinstance(node, dmc.Text)]


def test_a_pattern_draws_each_metric_in_a_color_of_its_own_and_tells_the_runs_apart_by_their_dashes() -> None:
    """`train/loss_*` is one chart of the loss per step and per epoch, named by what the `*` stood for."""
    chart = LineChart.render(
        LineChartSettings(metrics=["train/loss_*"], x_axis="step"),
        _frame(["train/loss_step", "train/loss_epoch"]),
    )

    assert _series(chart) == [
        (f"{run} · {metric}", series_color(index), dash.dasharray)
        for index, metric in enumerate(["step", "epoch"])
        for run, dash in (("a", SeriesDash.SOLID), ("b", SeriesDash.DASH))
    ]
    assert [text for text in _texts(chart) if text in ("step", "epoch")] == ["step", "epoch"]


def test_a_pattern_that_names_one_metric_draws_it_as_a_chart_of_that_one() -> None:
    chart = LineChart.render(LineChartSettings(metrics=["train/*"], x_axis="step"), _frame(["train/loss"]))

    assert _series(chart) == [
        (run, series_color(run_id), series_dash(run_id).dasharray) for run_id, run in ((1, "a"), (2, "b"))
    ]


def test_a_chart_draws_no_more_metrics_than_its_cap_and_says_how_many_it_left_out() -> None:
    chart = LineChart.render(
        LineChartSettings(metrics=["m*"], x_axis="step", max_metrics=2, legend=Legend.HIDDEN),
        _frame(["m1", "m2", "m3"]),
    )

    assert {label.split(" · ")[1] for label, _, _ in _series(chart)} == {"1", "2"}
    assert "1 more metrics not drawn: raise max_metrics" in _texts(chart)


def test_group_by_draws_the_bands_of_one_metric_alone() -> None:
    with pytest.raises(ValidationError, match="name one"):
        LineChartSettings(metrics=["train/*"], x_axis="step", group_by="lr")


@pytest.mark.parametrize(
    "saved",
    [
        pytest.param({"column": "loss"}, id="its one column"),
        pytest.param({"metrics": ["loss"], "read_sample_size": 50_000}, id="how large a sample to read"),
    ],
)
def test_a_line_chart_saved_with_a_setting_it_had_before_loads(saved: dict[str, object]) -> None:
    loaded = LineChartSettings.model_validate({**saved, "x_axis": "step"})

    assert loaded == LineChartSettings(metrics=["loss"], x_axis="step")


def test_a_pattern_is_read_as_the_metrics_it_names() -> None:
    request = LineChart.data_request(LineChartSettings(metrics=["train/*", "val/loss"], x_axis="step"))

    assert (request.metrics, request.metric_patterns) == ({"val/loss", "step"}, {"train/*"})
    assert request.reductions.default == MetricReduction.SLICED
