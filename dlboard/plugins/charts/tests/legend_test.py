"""
Each chart's `legend` setting (`_legend.py`): shown, hidden, or by default only where it names what the run table can't.

A run's color is keyed by the run table beside the charts, so a chart of the runs in their colors draws no legend by
default; one of groups (whose colors are theirs), or the histogram's rows (whose colors are the values'), does.
"""

from __future__ import annotations

import typing

import dash_mantine_components as dmc
import pandas as pd
import pytest
from dash import dcc, html

from dlboard.conftest import props
from dlboard.models import (
    RUN_NAME_COLUMN,
    Histogram,
    RenderContext,
    SampleSpreadRequest,
    SeriesBand,
    SeriesBandRequest,
    histogram_column,
    hparam_column,
)
from dlboard.plugins.charts._legend import LEGEND_MAX_HEIGHT, Legend
from dlboard.plugins.charts.bar_chart import BarChart, BarChartSettings
from dlboard.plugins.charts.histogram import HistogramChart, HistogramChartSettings
from dlboard.plugins.charts.line_chart import LineChart, LineChartSettings
from dlboard.plugins.charts.sample_spread import SampleSpreadChart, SampleSpreadSettings
from dlboard.plugins.charts.scatter import ScatterChart, ScatterSettings
from dlboard.plugins.charts.series_band import SeriesBandChart, SeriesBandSettings
from dlboard.serve._pages._experiment._panel_data import build_series_band_dataframe

if typing.TYPE_CHECKING:
    from dash.development.base_component import Component

type _Chart = typing.Literal[
    "line",
    "bar",
    "scatter",
    "grouped line",
    "series band",
    "grouped series band",
    "sample spread",
    "histogram",
]

_RUNS = (1, 2, 3)


def _sweep() -> pd.DataFrame:
    """Three runs' losses over two steps, a histogram at each, and their learning rate (two runs share one)."""
    frame = pd.DataFrame(
        [
            {
                "run_id": run,
                "step": step,
                "loss": 1.0 / (run + step),
                histogram_column("grad"): Histogram(edges=[0.0, 1.0, 2.0], counts=[run, step + 1]),
                RUN_NAME_COLUMN: f"run-{run}",
            }
            for run in _RUNS
            for step in (0, 1)
        ]
    )
    frame[hparam_column("lr")] = [0.1 if run < 3 else 0.01 for run in frame["run_id"]]
    return frame


def _band(request: SeriesBandRequest | SampleSpreadRequest, groups: tuple[str, ...]) -> pd.DataFrame:
    """Each run's band of what `request` asks for at step 0, in each of `groups`."""
    bands = [
        SeriesBand(run, group, 0, 2, 1.0, 1.0, 1.0, 3.0, 3.0, 2.0, "a", "b")
        for run in _RUNS
        for group in groups
    ]
    return build_series_band_dataframe(request, bands)


def _render(chart: _Chart, legend: Legend) -> Component:
    context = RenderContext()
    match chart:
        case "line":
            rendered = LineChart.render(
                LineChartSettings(metrics=["loss"], x_axis="step", legend=legend), _sweep()
            )
        case "bar":
            rendered = BarChart.render(
                BarChartSettings(metrics=["loss"], x_axis="lr", legend=legend), _sweep()
            )
        case "scatter":
            rendered = ScatterChart.render(ScatterSettings(x="lr", y="loss", legend=legend), _sweep())
        case "grouped line":
            settings = LineChartSettings(metrics=["loss"], x_axis="step", group_by="lr", legend=legend)
            rendered = LineChart.render_in(settings, _sweep(), context)
        case "series band":
            settings = SeriesBandSettings(metrics=["m*"], runs=3, legend=legend)
            (request,) = SeriesBandChart.data_request(settings).series
            rendered = SeriesBandChart.render_in(settings, _band(request, ("",)), context)
        case "grouped series band":
            settings = SeriesBandSettings(metrics=["acc/#/*"], group_by=1, runs=3, legend=legend)
            (request,) = SeriesBandChart.data_request(settings).series
            rendered = SeriesBandChart.render_in(settings, _band(request, ("cat", "dog")), context)
        case "sample spread":
            spread = SampleSpreadSettings(metrics=["gpu0"], runs=3, legend=legend)
            (samples,) = SampleSpreadChart.data_request(spread).spreads
            rendered = SampleSpreadChart.render_in(spread, _band(samples, ("gpu0",)), context)
        case "histogram":
            rendered = HistogramChart.render_in(
                HistogramChartSettings(key="grad", legend=legend), _sweep(), context
            )
    return rendered


def _legend_drawn(chart: Component) -> bool:
    """Whether `chart` draws a legend: Mantine's, Plotly's, or the names over a histogram's rows."""
    nodes = list(chart._traverse())
    if mantine := [node for node in nodes if isinstance(node, dmc.LineChart | dmc.BarChart)]:
        return bool(props(mantine[0]).get("withLegend"))
    if any(
        isinstance(node, html.Div) and "dl-histogram-run" in str(props(node).get("className"))
        for node in nodes
    ):
        return True
    (store,) = [node for node in nodes if isinstance(node, dcc.Store)]
    layout: dict[str, object] = props(store)["data"]["layout"]
    return bool(layout.get("showlegend"))


@pytest.mark.parametrize("legend", list(Legend))
@pytest.mark.parametrize(
    ("chart", "needed"),
    [
        ("line", False),
        ("bar", False),
        ("scatter", False),
        ("series band", False),
        ("sample spread", False),
        ("grouped line", True),
        ("grouped series band", True),
        ("histogram", True),
    ],
)
def test_a_chart_draws_its_legend_as_its_setting_says_and_by_default_only_where_it_is_needed(
    chart: _Chart, needed: bool, legend: Legend
) -> None:
    expected = {Legend.AUTO: needed, Legend.SHOWN: True, Legend.HIDDEN: False}[legend]
    assert _legend_drawn(_render(chart, legend)) is expected


def test_a_legend_of_runs_is_held_to_two_rows_so_the_plot_keeps_its_height() -> None:
    (chart,) = [node for node in _render("line", Legend.SHOWN)._traverse() if isinstance(node, dmc.LineChart)]
    assert props(chart)["legendProps"] == {
        "wrapperStyle": {"maxHeight": LEGEND_MAX_HEIGHT, "overflowY": "auto"}
    }
