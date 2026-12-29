"""
How much data a line chart may cost, set by what a screen can show of it rather than by how much was logged.

A line `width` pixels wide shows at most a highest and a lowest value in each of them, so two points a pixel
for each run draws everything there is to see: a point past that is read, sent and laid out for nothing, on
the server and in the browser alike. Each budget here is per run, so a page costs what it draws, whatever its
runs logged.

A budget the chart is still over is an expected failure that says what would meet it. Meeting one must remove
its mark: the strict xfail then reports it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np
import pendulum

from dlboard import models
from dlboard.conftest import find_all_props
from dlboard.models import ChartInstance, PanelInstance
from dlboard.plugins.charts.line_chart import LineChart
from dlboard.serve._pages._experiment._panel_data import fetch_panel_data

if TYPE_CHECKING:
    import pandas as pd

    from dlboard.plugins.data_stores.sqlite import SQLLiteStore

LineChart.register(allow_override=True)

_CHART = ChartInstance[Any, Any](
    chart_type=LineChart.name, parameters={"metrics": ["loss"], "x_axis": "step"}
)
_POINTS = 2 * _CHART.natural_width(models.DEFAULT_RENDER_CONTEXT)
"""The most points of a run that a line chart as wide as this one is drawn can show."""
_RUNS = 8


def _frame_of_runs(store: SQLLiteStore, experiment_id: models.ExperimentId, steps: int) -> pd.DataFrame:
    """
    What the chart is drawn from, of `_RUNS` runs that each logged `steps` values, no two of them at the same
    step.
    """
    for offset in range(_RUNS):
        run = store.create_run(models.NewRun(experiment_id=experiment_id))
        store.log_metrics(
            models.LoggedMetrics(
                metrics={"loss": 1.0 / (step + 1)},
                step=step * _RUNS + offset,
                experiment_id=experiment_id,
                run_id=run.id,
                timestamp_utc=pendulum.datetime(2026, 1, 1),
            )
            for step in range(steps)
        )
    panel = PanelInstance[Any, Any](name="p", charts=[_CHART])
    return fetch_panel_data(store, experiment_id, panel, run_ids=None).for_chart(_CHART)


def test_a_line_chart_reads_no_more_of_a_run_than_its_width_can_show(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    frame = _frame_of_runs(store, experiment_id, steps=2 * _POINTS)

    assert len(frame) <= _RUNS * _POINTS


def test_a_line_chart_sends_no_more_of_a_run_than_its_width_can_show(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    """A number sent is a point's x or its y, so a run may take two for each point."""
    chart = _CHART.render(_frame_of_runs(store, experiment_id, steps=_POINTS), models.DEFAULT_RENDER_CONTEXT)

    line_chart, *_ = find_all_props(chart, lambda props: "data" in props)
    sent = sum(value is not None for row in line_chart["data"] for value in row.values())
    assert sent <= _RUNS * 2 * _POINTS


def test_a_line_chart_of_many_metrics_draws_no_more_of_a_run_than_its_width_can_show(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    """Metrics that peak at different steps, whose own picks of what to draw would be of different steps."""
    metrics = [f"metric_{i}" for i in range(12)]
    chart = _CHART.model_copy(update={"parameters": {"metrics": metrics, "x_axis": "step"}})
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    store.log_metrics(
        models.LoggedMetrics(
            metrics=dict(zip(metrics, values, strict=True)),
            step=step,
            experiment_id=experiment_id,
            run_id=run.id,
            timestamp_utc=pendulum.datetime(2026, 1, 1),
        )
        for step, values in enumerate(np.random.default_rng(0).random((2 * _POINTS, len(metrics))).tolist())
    )
    panel = PanelInstance[Any, Any](name="p", charts=[chart])

    frame = fetch_panel_data(store, experiment_id, panel, run_ids=None).for_chart(chart)
    drawn = chart.render(frame, models.DEFAULT_RENDER_CONTEXT)

    line_chart, *_ = find_all_props(drawn, lambda props: "data" in props)
    assert len(line_chart["data"]) <= _POINTS
