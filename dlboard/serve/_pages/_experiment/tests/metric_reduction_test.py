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
from dlboard.models import ChartInstance, DataRequest, MetricReduction, MetricReductions, PanelInstance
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


def _train(store: SQLLiteStore, experiment_id: int) -> None:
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
]


@pytest.mark.parametrize("chart", _CHARTS)
def test_a_chart_is_drawn_the_same_from_one_row_per_run_as_from_every_step(
    store: SQLLiteStore, experiment_id: int, chart: ChartInstance[Any, Any], monkeypatch: pytest.MonkeyPatch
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
            {MetricReduction.LATEST: {"loss", "lr"}, MetricReduction.SAMPLED: {"acc", "step"}},
            id="different-metrics-each-as-asked",
        ),
        pytest.param(
            [_BAR, _LINE],
            {MetricReduction.LATEST: {"loss", "lr"}, MetricReduction.SAMPLED: {"loss", "step"}},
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
            {MetricReduction.LATEST: None, MetricReduction.SAMPLED: {"loss", "step"}},
            id="every-metric-as-the-table-asks-and-the-line-sampled",
        ),
        pytest.param([_chart("table", show_metrics=[])], {}, id="no-metrics"),
    ],
)
def test_a_panel_fetches_each_metric_as_little_as_every_chart_of_it_allows(
    charts: list[ChartInstance[Any, Any]], expected: dict[MetricReduction, set[str] | None]
) -> None:
    assert panel_data.metrics_by_reduction([chart.data_request() for chart in charts]) == expected


def test_a_panel_whose_charts_need_different_fetches_draws_each_from_its_own(
    store: SQLLiteStore, experiment_id: int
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


def test_a_panel_samples_a_long_series_as_finely_as_its_finest_line_chart_asks(
    store: SQLLiteStore, experiment_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A line chart that asks for no size of its own is drawn from the finer sample too: each series is read once."""
    monkeypatch.setenv("DLBOARD_SAMPLE_METRICS_OVER", "4")
    monkeypatch.setenv("DLBOARD_METRIC_SAMPLE_SIZE", "4")
    _train(store, experiment_id)
    coarse = _chart("line", column="loss", x_axis="step")
    fine = _chart("line", column="loss", x_axis="step", read_sample_size=16)

    def most_read(*charts: ChartInstance[Any, Any]) -> list[int]:
        panel = PanelInstance[pd.DataFrame, object](name="p", charts=list(charts))
        data = panel_data.fetch_panel_data(store, experiment_id, panel, run_ids=None)
        return [data.for_chart(chart).groupby("run_id").loss.count().max() for chart in charts]

    [alone] = most_read(coarse)
    together = most_read(coarse, fine)
    assert alone <= 4 < together[0] <= 16
    assert together[0] == together[1]


def test_a_line_chart_zoomed_into_steps_few_enough_reads_each_of_them_beside_a_sample_of_the_rest(
    store: SQLLiteStore, experiment_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The zoom is read apart from the whole series beside it, in each experiment of a comparison (#958)."""
    monkeypatch.setenv("DLBOARD_SAMPLE_METRICS_OVER", "4")
    monkeypatch.setenv("DLBOARD_METRIC_SAMPLE_SIZE", "4")
    shared = store.get_experiment(experiment_id)
    assert shared is not None
    other = store.create_experiment(models.NewExperiment(project_id=shared.project_id)).id
    for experiment in (experiment_id, other):
        _train(store, experiment)
    whole = _chart("line", column="loss", x_axis="step")
    zoomed = _chart("line", column="loss", x_axis="step", first_step=10, last_step=13)
    panel = PanelInstance[pd.DataFrame, object](name="p", charts=[whole, zoomed])

    scope = {
        e: frozenset(run.id for run in store.get_runs(e, limit=None, run_ids=None))
        for e in (experiment_id, other)
    }
    data = panel_data.scope_panel_data(store, scope, panel)

    assert data.for_chart(whole).groupby("run_id").loss.count().max() <= 4
    assert data.for_chart(zoomed).groupby("run_id").step.apply(sorted).tolist() == [[10, 11, 12, 13]] * 6


def test_a_mean_beside_a_line_of_the_same_metric_is_read_as_a_mean_and_the_line_as_its_series(
    store: SQLLiteStore, experiment_id: int
) -> None:
    """The mean is the database's to compute: a panel reads it so, not the history the line beside it needs (#364)."""
    _train(store, experiment_id)
    mean = _chart(
        "table", rows=TableRows.RUN, aggregate=Aggregate.MEAN, show_metrics=["loss"], show_hparams=[]
    )
    line = _chart("line", column="loss", x_axis="step")
    panel = PanelInstance[pd.DataFrame, object](name="p", charts=[mean, line])

    data = panel_data.fetch_panel_data(store, experiment_id, panel, run_ids=None)

    assert set(data.metrics) == {MetricReduction.MEAN, MetricReduction.SAMPLED}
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
