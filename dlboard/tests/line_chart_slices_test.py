"""
A line chart of a run too long to draw every value of: read from the store in slices, and drawn from them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import pendulum
import pytest

from dlboard import models
from dlboard.conftest import find_all_props, seed_runs
from dlboard.models import ChartInstance, PanelInstance
from dlboard.plugins.charts.line_chart import LineChart
from dlboard.serve._pages._experiment._panel_data import fetch_panel_data

if TYPE_CHECKING:
    from dash.development.base_component import Component
    from pydantic import JsonValue

    from dlboard.plugins.data_stores.sqlite import SQLLiteStore

LineChart.register(allow_override=True)

_LONG = 512
"""Steps of a long run, whose slices are of 32."""
_NOISE = np.random.default_rng(0).normal(size=_LONG)


def _drawn(
    store: SQLLiteStore, experiment_id: models.ExperimentId, *runs: np.ndarray, **settings: JsonValue
) -> tuple[list[models.RunId], Component]:
    """
    A chart of runs that each logged one of `runs`, a value a step (and an `lr` of 0.1), as its panel draws
    it.
    """
    run_ids = seed_runs(store, [models.NewRun(experiment_id=experiment_id)] * len(runs))
    for run_id, values in zip(run_ids, runs, strict=True):
        store.log_hyperparams(models.NewHyperParams.from_raw(run_id, experiment_id, {"lr": 0.1}))
        store.log_metrics(
            models.LoggedMetrics(
                metrics={"loss": float(value)},
                step=step,
                experiment_id=experiment_id,
                run_id=run_id,
                timestamp_utc=pendulum.datetime(2026, 1, 1).add(seconds=step),
            )
            for step, value in enumerate(values)
        )
    chart = ChartInstance[Any, Any](
        chart_type=LineChart.name,
        parameters={"metrics": ["loss"], "x_axis": "step", "max_points": 32} | settings,
    )
    data = fetch_panel_data(store, experiment_id, PanelInstance(name="p", charts=[chart]), run_ids=None)
    return run_ids, chart.render(data.for_chart(chart), models.DEFAULT_RENDER_CONTEXT)


def _line(
    drawn: Component, run_id: models.RunId, x_axis: str = "step", suffix: str = ""
) -> dict[float, float]:
    """What a run's line is drawn through, by x."""
    chart, *_ = find_all_props(drawn, lambda props: "data" in props)
    return {row[x_axis]: row[f"{run_id}{suffix}"] for row in chart["data"] if f"{run_id}{suffix}" in row}


def test_a_long_run_is_drawn_through_the_lowest_and_highest_of_each_slice_and_a_short_one_through_every_value(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    (long, short), drawn = _drawn(store, experiment_id, _NOISE, _NOISE[:20])

    slices = {start: _NOISE[start : start + 32] for start in range(0, _LONG, 32)}
    assert _line(drawn, long) == {
        **{start: values.min() for start, values in slices.items()},
        **{start + 31: values.max() for start, values in slices.items()},
    }
    assert set(_line(drawn, long, suffix="__slice")) == {start + 31 for start in slices}
    assert set(_line(drawn, short).values()) <= set(_NOISE[:20])
    assert max(_line(drawn, short)) == 19


@pytest.mark.parametrize("smoothing", [0.3, 0.9, 0.99])
def test_a_smoothed_long_run_is_drawn_on_the_curve_of_every_value_it_logged(
    store: SQLLiteStore, experiment_id: models.ExperimentId, smoothing: float
) -> None:
    (run,), drawn = _drawn(store, experiment_id, _NOISE, smoothing=smoothing)

    curve = pd.Series(_NOISE).ewm(alpha=1 - smoothing, adjust=True).mean()
    line = _line(drawn, run)
    assert list(line) == list(range(31, _LONG, 32))
    assert list(line.values()) == pytest.approx(curve[list(line)].tolist())
    assert _line(drawn, run, suffix="__raw")[31] == _NOISE[:32].max()
    assert _line(drawn, run, suffix="__low")[31] == _NOISE[:32].min()


def test_a_long_run_is_drawn_over_its_times_as_over_its_steps(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    (run,), drawn = _drawn(store, experiment_id, _NOISE, x_axis="timestamp_utc", x_axis_type="date")

    start = pendulum.datetime(2026, 1, 1).timestamp() * 1000
    line = _line(drawn, run, "timestamp_utc")
    assert line[start] == _NOISE[:32].min()
    assert line[start + 31_000] == _NOISE[:32].max()
    assert len(line) == 2 * _LONG / 32


def test_a_log_scale_places_what_it_can_of_a_slice(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    """A slice from below 0 to above it is drawn at its highest value alone."""
    values = np.abs(_NOISE) + 1
    values[40] = -1.0

    (run,), drawn = _drawn(store, experiment_id, values, y_scale="log")

    line = _line(drawn, run)
    assert min(line.values()) > 0
    assert 32 not in line
    assert line[63] == values[32:64].max()
    texts = [props["children"] for props in find_all_props(drawn, lambda props: "children" in props)]
    assert any("at least 1 values at or below 0 left out" in str(text) for text in texts)


def test_a_group_of_long_runs_is_their_mean_in_a_band_of_all_they_logged(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    runs = [_NOISE, _NOISE[::-1] + 3]

    _, drawn = _drawn(store, experiment_id, *runs, group_by="lr")

    figure = next(iter(find_all_props(drawn, lambda props: "data" in props and "layout" in props["data"])))[
        "data"
    ]
    highest, lowest, mean = figure["data"]
    assert mean["x"] == list(range(31, _LONG, 32))
    slices = np.array(runs).reshape(2, -1, 32)
    assert mean["y"] == pytest.approx(slices.mean(axis=2).mean(axis=0).tolist())
    assert highest["y"] == slices.max(axis=(0, 2)).tolist()
    assert lowest["y"] == slices.min(axis=(0, 2)).tolist()
