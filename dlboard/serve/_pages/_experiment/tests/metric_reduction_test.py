"""A chart that reads one value per run is drawn the same from a row per run as from every step."""

from __future__ import annotations

import dataclasses
import json
import math
from typing import TYPE_CHECKING, Any

import pandas as pd
import pendulum
import pytest
from dash._utils import to_json

from dlboard import models
from dlboard.conftest import EVERY_STORE_BACKEND, StoreBackend
from dlboard.models import (
    ChartInstance,
    DataRequest,
    MetricReduction,
    MetricReductions,
    PanelInstance,
)
from dlboard.plugins.charts._table_settings import Aggregate, TableRows
from dlboard.plugins.charts.bar_chart import BarChart
from dlboard.plugins.charts.line_chart import LineChart
from dlboard.plugins.charts.table_chart import TableChart
from dlboard.serve._pages._experiment import _panel_data as panel_data

if TYPE_CHECKING:
    from dash.development.base_component import Component

    from dlboard.plugins.data_stores.sqlite import SQLLiteStore

BarChart.register(allow_override=True)
LineChart.register(allow_override=True)
TableChart.register(allow_override=True)

_TS = pendulum.datetime(2026, 1, 1, tz="UTC")


@pytest.fixture(params=EVERY_STORE_BACKEND)
def store_backend(request: pytest.FixtureRequest) -> StoreBackend:
    return request.param


def _train(store: SQLLiteStore, experiment_id: models.ExperimentId) -> None:
    """Three runs: a metric at every step, one at every tenth, a diverged last step, a re-sent step."""
    for lr, last in ((0.1, 0.25), (0.2, math.nan), (0.1, 1.5)):
        run = store.create_run(models.NewRun(experiment_id=experiment_id))
        store.log_hyperparams(models.NewHyperParams.from_raw(run.id, experiment_id, {"lr": lr}))
        steps = [
            models.LoggedMetrics(
                metrics={"loss": 1.0 / (step + 1) + lr} | ({"acc": step / 100} if step % 10 == 9 else {}),
                step=step,
                experiment_id=experiment_id,
                run_id=run.id,
                timestamp_utc=_TS.add(seconds=step),
            )
            for step in range(30)
        ]
        resent = steps[5].model_copy(update={"metrics": {"loss": 99.0}})
        diverged = steps[-1].model_copy(update={"metrics": {"loss": last}})
        store.log_metrics([*steps[:-1], resent, diverged])
        store.log_metrics([steps[5]])  # the newest write of step 5 is the original one


_ASKED = ChartInstance.data_request


def _whole(chart: ChartInstance[Any, Any]) -> DataRequest:
    """What `chart` asks for, but every metric of it whole."""
    return dataclasses.replace(_ASKED(chart), reductions=MetricReductions())


def _drawn(chart: ChartInstance[Any, Any], frame: pd.DataFrame) -> object:
    """What `chart` draws from `frame`, as data: a mean computed in SQL and in pandas agree to rounding, not to the bit."""
    rendered: Component = chart.render(frame)
    text: str = to_json(rendered)
    return json.loads(text, parse_float=lambda text: round(float(text), 9))


_CHARTS = [
    pytest.param(
        ChartInstance(
            chart_type=TableChart.name,
            parameters={"show_metrics": ["loss", "acc"], "show_hparams": ["lr"], "aggregate": aggregate},
        ),
        id=f"table-{aggregate}",
    )
    for aggregate in Aggregate
] + [
    pytest.param(
        ChartInstance(chart_type=BarChart.name, parameters={"column": "loss", "x_axis": "lr"}),
        id="bar-by-hparam",
    ),
    pytest.param(
        ChartInstance(chart_type=BarChart.name, parameters={"column": "loss", "x_axis": "acc"}),
        id="bar-by-metric",
    ),
    pytest.param(
        ChartInstance(chart_type=BarChart.name, parameters={"column": "loss", "x_axis": "run_id"}),
        id="bar-by-run",
    ),
    *(
        pytest.param(
            ChartInstance(
                chart_type=BarChart.name, parameters={"column": "loss", "aggregation": aggregation}
            ),
            id=f"bar-{aggregation}",
        )
        for aggregation in ("mean", "min", "max")
    ),
]


@pytest.mark.parametrize("chart", _CHARTS)
def test_a_chart_is_drawn_the_same_from_one_row_per_run_as_from_every_step(
    store: SQLLiteStore,
    experiment_id: models.ExperimentId,
    chart: ChartInstance[Any, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _train(store, experiment_id)
    panel = PanelInstance[pd.DataFrame, object](name="p", charts=[chart])
    assert chart.data_request().reductions.default is not MetricReduction.HISTORY

    reduced = panel_data.fetch_panel_data(store, experiment_id, panel, run_ids=None).for_chart(chart)
    monkeypatch.setattr(ChartInstance, "data_request", _whole)
    whole = panel_data.fetch_panel_data(store, experiment_id, panel, run_ids=None).for_chart(chart)

    assert len(reduced) < len(whole)
    assert _drawn(chart, reduced) == _drawn(chart, whole)


def _chart(chart_type: str, **parameters: Any) -> ChartInstance[Any, Any]:  # noqa: ANN401
    return ChartInstance(chart_type=chart_type, parameters=parameters)


_LINE = _chart("line", column="loss", x_axis="step")
_BAR = _chart("bar", column="loss", x_axis="lr")


@pytest.mark.parametrize(
    ("charts", "expected"),
    [
        pytest.param([_BAR], {MetricReduction.LATEST: {"loss", "lr"}}, id="one-chart"),
        pytest.param(
            [_BAR, _chart("line", column="acc", x_axis="step")],
            {MetricReduction.LATEST: {"loss", "lr"}, MetricReduction.SLICED: {"acc", "step"}},
            id="different-metrics-each-as-asked",
        ),
        pytest.param(
            [_BAR, _LINE],
            {MetricReduction.LATEST: {"loss", "lr"}, MetricReduction.SLICED: {"loss", "step"}},
            id="a-metric-they-disagree-on-is-read-both-ways",
        ),
        pytest.param(
            [_chart("table", show_metrics=["*"])], {MetricReduction.LATEST: None}, id="every-metric-as-asked"
        ),
        pytest.param(
            [_chart("table", show_metrics=["*"]), _BAR],
            {MetricReduction.LATEST: None},
            id="every-metric-when-all-ask-the-same",
        ),
        pytest.param(
            [_chart("table", show_metrics=["*"]), _LINE],
            {MetricReduction.LATEST: None, MetricReduction.SLICED: {"loss", "step"}},
            id="every-metric-as-the-table-asks-and-the-line-sliced",
        ),
        pytest.param([_chart("table", show_metrics=[])], {}, id="no-metrics"),
    ],
)
def test_a_panel_fetches_each_metric_as_little_as_every_chart_of_it_allows(
    charts: list[ChartInstance[Any, Any]], expected: dict[MetricReduction, set[str] | None]
) -> None:
    assert panel_data.metrics_by_reduction([chart.data_request() for chart in charts]) == expected


def test_a_panel_whose_charts_need_different_fetches_draws_each_from_its_own(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    _train(store, experiment_id)
    bar = _chart("bar", column="loss", x_axis="lr")
    line = _chart("line", column="acc", x_axis="step")
    panel = PanelInstance[pd.DataFrame, object](name="p", charts=[bar, line])

    data = panel_data.fetch_panel_data(store, experiment_id, panel, run_ids=None)

    bars, lines = data.for_chart(bar), data.for_chart(line)
    # `acc` is every step the run logged it at; `loss`, which only the bar chart wants, is each run's last.
    assert "acc" not in bars
    assert "loss" not in lines
    assert lines.groupby("run_id").acc.count().tolist() == [
        2,
        2,
        2,
    ]  # step 29 diverged: it logged only a loss
    assert bars.groupby("run_id").loss.count().tolist() == [1, 1, 1]


def test_a_line_chart_names_the_runs_it_leaves_out(
    store: SQLLiteStore, experiment_id: models.ExperimentId, monkeypatch: pytest.MonkeyPatch
) -> None:
    """However it draws the others: a group is of the runs drawn."""
    monkeypatch.setenv("DLBOARD_MAX_METRIC_VALUES", "70")  # two of the three runs' 31 values
    _train(store, experiment_id)
    oldest = min(store.get_runs(experiment_id, run_ids=None), key=lambda run: run.id)

    def said(**settings: object) -> str:
        chart = _chart("line", column="loss", x_axis="step", max_points=4, **settings)
        panel = PanelInstance[pd.DataFrame, object](name="p", charts=[chart])
        data = panel_data.fetch_panel_data(store, experiment_id, panel, run_ids=None)
        return json.dumps(_drawn(chart, data.for_chart(chart)))

    alone, grouped = said(), said(group_by="lr")
    for text in (alone, grouped):
        assert "1 of 3 runs not drawn" in text
        assert f"Show fewer runs to see the others: {oldest.name}" in text
    assert "2 groups of 2 runs" in grouped
    monkeypatch.undo()
    assert "not drawn" not in said()


def test_a_line_against_another_metric_names_the_runs_left_out_of_either(
    store: SQLLiteStore, experiment_id: models.ExperimentId, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run has a line only where it logged both, so one that never logged the other is not among them."""
    many = 2 * models.DEFAULT_SLICES + 1
    monkeypatch.setenv("DLBOARD_MAX_METRIC_VALUES", str(2 * many))
    logged = {  # how many steps of each, the oldest run first
        "no-x": {"loss": many},
        "x-unread": {"loss": 5, "examples": many},
        "loss-unread": {"loss": many, "examples": 5},
        "read": {"loss": many, "examples": many},
        "newest": {"loss": many, "examples": many},
    }
    for name, steps in logged.items():
        run = store.create_run(models.NewRun(experiment_id=experiment_id, name=name))
        store.log_metrics(
            models.LoggedMetrics(
                metrics={key: float(step) for key, held in steps.items() if step < held},
                step=step,
                experiment_id=experiment_id,
                run_id=run.id,
                timestamp_utc=_TS.add(seconds=step),
            )
            for step in range(many)
        )
    chart = _chart("line", column="loss", x_axis="examples")
    panel = PanelInstance[pd.DataFrame, object](name="p", charts=[chart])

    said = json.dumps(
        _drawn(chart, panel_data.fetch_panel_data(store, experiment_id, panel, run_ids=None).for_chart(chart))
    )

    assert "2 of 4 runs not drawn" in said
    assert "Show fewer runs to see the others: loss-unread, x-unread" in said


def test_a_mean_beside_a_line_of_the_same_metric_is_read_as_a_mean_and_the_line_as_its_series(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    """The mean is the database's to compute: a panel reads it so, not the history the line beside it needs (#364)."""
    _train(store, experiment_id)
    mean = _chart(
        "table", rows=TableRows.RUN, aggregate=Aggregate.MEAN, show_metrics=["loss"], show_hparams=[]
    )
    line = _chart("line", column="loss", x_axis="step")
    panel = PanelInstance[pd.DataFrame, object](name="p", charts=[mean, line])

    data = panel_data.fetch_panel_data(store, experiment_id, panel, run_ids=None)

    assert set(data.metrics) == {MetricReduction.MEAN, MetricReduction.SLICED}
    assert data.for_chart(mean).groupby("run_id").loss.count().tolist() == [1, 1, 1]
    assert data.for_chart(line).groupby("run_id").loss.count().tolist() == [30, 29, 30]  # the second diverged
    alone = PanelInstance[pd.DataFrame, object](name="p", charts=[mean])
    assert _drawn(mean, data.for_chart(mean)) == _drawn(
        mean, panel_data.fetch_panel_data(store, experiment_id, alone, run_ids=None).for_chart(mean)
    )


@pytest.mark.parametrize("aggregate", list(Aggregate))
def test_a_table_of_runs_reads_each_metric_as_the_reduction_of_its_aggregate(aggregate: Aggregate) -> None:
    """`Aggregate` and `MetricReduction` name the same reductions by the same values, so a table needs no mapping."""
    chart = _chart("table", rows=TableRows.RUN, aggregate=aggregate)

    assert chart.data_request().reductions.default.value == aggregate.value
    assert chart.data_request().reductions.of("loss") is MetricReduction(aggregate.value)
