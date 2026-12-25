"""
The sample spread chart: each run's metric as its mean between what its samples were, a line per metric and
run.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest
from pydantic import ValidationError

from dlboard.models import DataRequest, SampleSpreadRequest, SeriesBand
from dlboard.plugins.charts.sample_spread import SampleSpreadChart, SampleSpreadSettings
from dlboard.plugins.charts.series_band import SeriesBandHover, SpreadOf
from dlboard.plugins.charts.tests.series_band_test import _figure
from dlboard.serve import series_color
from dlboard.serve._pages._experiment._panel_data import build_series_band_dataframe

if TYPE_CHECKING:
    from collections.abc import Sequence

    import dash_mantine_components as dmc

_GPU = "system/hw.gpu.utilization/gpu"


def _window(run: int, metric: str, step: int = 0, samples: int = 300) -> SeriesBand:
    """A window of a GPU that stalled for part of it: its mean is far from its median, and from its lowest."""
    return SeriesBand(run, metric, step, samples, 0.0, 60.0, 95.0, 97.0, 100.0, 80.0, "", "")


def _rendered(settings: SampleSpreadSettings, bands: Sequence[SeriesBand]) -> dmc.Stack:
    (request,) = SampleSpreadChart.data_request(settings).spreads
    return SampleSpreadChart.render(settings, build_series_band_dataframe(request, bands))


def _hover(figure: dict[str, Any]) -> SeriesBandHover:
    return SeriesBandHover.model_validate(cast("object", figure["layout"]["meta"]))


def test_the_chart_asks_for_the_samples_of_its_metrics_in_place_of_their_values() -> None:
    settings = SampleSpreadSettings(metrics=[f"{_GPU}#"], grid=100, runs=3, max_metrics=4)

    assert SampleSpreadChart.data_request(settings) == DataRequest(
        spreads=frozenset({SampleSpreadRequest(frozenset({f"{_GPU}#"}), grid=100, runs=3, max_metrics=4)})
    )
    assert SampleSpreadChart.data_request(SampleSpreadSettings()) == DataRequest()


@pytest.mark.parametrize(
    "kwargs", [{"grid": 1}, {"grid": 501}, {"runs": 0}, {"runs": 25}, {"max_metrics": 0}, {"max_metrics": 25}]
)
def test_the_chart_bounds_its_points_and_its_lines(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SampleSpreadSettings(**kwargs)


def test_a_line_is_the_mean_the_run_logged_and_its_tooltip_says_the_median_too() -> None:
    chart = _rendered(
        SampleSpreadSettings(metrics=[f"{_GPU}0"]), [_window(1, f"{_GPU}0"), _window(1, f"{_GPU}0", 100)]
    )
    figure = _figure(chart)

    hover = _hover(figure)
    (line,) = hover.lines
    assert hover.spread_of is SpreadOf.SAMPLES
    assert (line.center, line.beside) == ([80.0, 80.0], [95.0, 95.0])
    assert [figure["data"][stroke]["y"] for stroke in line.strokes] == [[80.0, 80.0]]
    assert "600 samples in 2 points, a mean line" in str(chart)


def test_a_run_of_one_window_is_a_dot_where_a_line_would_be_nothing() -> None:
    figure = _figure(_rendered(SampleSpreadSettings(metrics=[f"{_GPU}0"]), [_window(1, f"{_GPU}0")]))

    ((trace),) = [trace for trace in figure["data"] if trace.get("name")]
    assert trace["mode"] == "markers"


def test_one_metric_is_a_line_a_run_in_its_own_color_and_several_are_named_by_what_tells_them_apart() -> None:
    one = _figure(
        _rendered(SampleSpreadSettings(metrics=[f"{_GPU}0"]), [_window(run, f"{_GPU}0") for run in (3, 12)])
    )
    several = _figure(
        _rendered(SampleSpreadSettings(metrics=[f"{_GPU}#"]), [_window(3, f"{_GPU}{gpu}") for gpu in (0, 1)])
    )

    drawn = _hover(one).lines
    assert [(line.label, line.color) for line in drawn] == [
        ("Run 3", series_color(3)),
        ("Run 12", series_color(12)),
    ]
    assert not one["layout"]["showlegend"]
    grouped = _hover(several).lines
    assert [line.label for line in grouped] == ["0", "1"]
    assert len({line.color for line in grouped}) == 2
    assert several["layout"]["showlegend"]


@pytest.mark.parametrize(
    ("runs", "drawn"), [(1, True), (4, True), (5, False)], ids=["alone", "a-few", "too-many-to-tell-apart"]
)
def test_a_few_lines_keep_their_extremes_in_sight(runs: int, *, drawn: bool) -> None:
    """
    A spike of seconds is in nothing else that is drawn: a chart of a few runs must not wait for a hover to
    show it.
    """
    figure = _figure(
        _rendered(
            SampleSpreadSettings(metrics=[f"{_GPU}0"]), [_window(run, f"{_GPU}0") for run in range(runs)]
        )
    )

    fills: list[str] = [figure["data"][line.outer]["fillcolor"] for line in _hover(figure).lines]
    assert [float(fill.split("/")[-1]) > 0 for fill in fills] == [drawn] * runs


@pytest.mark.parametrize(("metrics", "runs"), [(1, 12), (2, 12), (8, 3), (12, 2), (24, 1), (100, 1), (0, 12)])
def test_more_metrics_are_drawn_of_fewer_runs(metrics: int, runs: int) -> None:
    request = SampleSpreadRequest(frozenset({"*"}), grid=200, runs=12, max_metrics=24)

    assert request.runs_for(metrics) == runs


def test_requests_that_read_differently_are_in_columns_of_their_own() -> None:
    base = SampleSpreadRequest(frozenset({"a"}), grid=200, runs=12, max_metrics=12)
    others = [
        SampleSpreadRequest(frozenset({"b"}), grid=200, runs=12, max_metrics=12),
        SampleSpreadRequest(frozenset({"a"}), grid=100, runs=12, max_metrics=12),
        SampleSpreadRequest(frozenset({"a"}), grid=200, runs=1, max_metrics=12),
        SampleSpreadRequest(frozenset({"a"}), grid=200, runs=12, max_metrics=1),
    ]

    assert len({request.column for request in [base, *others]}) == 5
