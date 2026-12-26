"""
What a chart's stamp says without reading it: a poll reads again only the charts whose data may have changed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, assert_never

import pendulum
from dash import no_update
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from dlboard import models
from dlboard.models import ChartInstance, PanelInstance
from dlboard.plugins.charts.bar_chart import BarChart
from dlboard.plugins.charts.line_chart import LineChart
from dlboard.plugins.charts.series_band import SeriesBandChart
from dlboard.plugins.charts.table_chart import TableChart
from dlboard.serve._pages._experiment import _chart_view as chart_view
from dlboard.serve._pages._experiment import _page_model as page_model
from dlboard.serve._pages._experiment import _page_repository as repo
from dlboard.serve._pages._experiment import _panel_data as panel_data
from dlboard.serve._pages._experiment._page_edits import (
    fetch_open_panel_dataframes,
    refresh_chart_bodies,
)
from dlboard.serve._pages._experiment._paging import Paging

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest

    from dlboard.plugins.data_stores.sqlite import SQLLiteStore
    from dlboard.serve._pages._experiment._page_edits import Redrawn

for _type in (BarChart, LineChart, SeriesBandChart, TableChart):
    _type.register(allow_override=True)

_LOSS = ChartInstance[Any, Any](chart_type="line", parameters={"metrics": ["loss"], "x_axis": "step"})
_CHARTS = [
    _LOSS,
    ChartInstance[Any, Any](
        chart_type="line", parameters={"metrics": ["acc"], "x_axis": "step", "group_by": "lr"}
    ),
    ChartInstance[Any, Any](chart_type="line", parameters={"metrics": ["*"], "x_axis": "timestamp_utc"}),
    ChartInstance[Any, Any](
        chart_type="table",
        parameters={"show_metrics": ["l*"], "show_hparams": ["lr"], "aggregate": "mean"},
    ),
    ChartInstance[Any, Any](chart_type="series_band", parameters={"metrics": ["l*"], "every_value": True}),
]


@dataclass(slots=True)
class _Screen:
    """
    A page of `_CHARTS` as a browser holds it: what each was drawn from, and what a poll reads and redraws of
    it.
    """

    store: SQLLiteStore
    page: page_model.BasicExperimentPage

    @classmethod
    def of(cls, store: SQLLiteStore, experiment_id: int) -> _Screen:
        page = store.get_or_create_page(page_model.BasicExperimentPage, experiment_id=experiment_id)
        panel = PanelInstance[Any, Any](name="p", charts=_CHARTS)
        store.update_page(page.model_copy(update={"panels": [panel]}))
        return cls(store, repo.load_page(store, repo.ExperimentRef(experiment_id, None)))

    def drawn(self) -> dict[tuple[str, int | None], panel_data.DrawnFrom]:
        """What a page load draws each chart from."""
        paging = Paging().viewing(tab="", open_panels=["p"])
        data = panel_data.panel_frames(self.store, self.page, paging, ["p"])["p"]
        return {
            ("p", i): panel_data.DrawnFrom(
                panel_data.chart_data_fingerprint(data.for_chart(chart)), data.stamp(chart)
            )
            for i, chart in enumerate(_CHARTS)
        }

    def poll(
        self, shown: dict[tuple[str, int | None], panel_data.DrawnFrom]
    ) -> tuple[dict[str, panel_data.PanelData], Redrawn]:
        """What a poll of the charts `shown` reads, and what it changes."""
        ids = [
            chart_view.ChartID.model_validate(chart_view.CHART_BODY.of("p", i)) for i in range(len(_CHARTS))
        ]
        read, ok = fetch_open_panel_dataframes(self.store, self.page, ids, Paging(), shown)
        assert ok
        return read, refresh_chart_bodies(ids, {"p": self.page.panels[0]}, read, shown, page_size=12)


@dataclass(frozen=True, slots=True)
class _Log:
    """The run (by index) logs `value` under `key` at `step`."""

    run: int
    key: str
    step: int
    value: float | None


@dataclass(frozen=True, slots=True)
class _Tune:
    """The run logs its hyperparameters."""

    run: int
    lr: float


@dataclass(frozen=True, slots=True)
class _Delete:
    """The run goes to the Trash."""

    run: int


type _Change = _Log | _Tune | _Delete
_RUN = st.integers(0, 1)
_CHANGES = st.lists(
    st.builds(
        _Log,
        _RUN,
        st.sampled_from(["loss", "acc", "lone"]),
        st.integers(0, 3),
        st.none() | st.sampled_from([0.0, 1.0, float("nan")]),
    )
    | st.builds(_Tune, _RUN, st.sampled_from([0.1, 0.2]))
    | st.builds(_Delete, _RUN),
    max_size=6,
)


def _apply(store: SQLLiteStore, runs: list[models.Run], change: _Change, at: int) -> None:
    run = runs[change.run]
    match change:
        case _Log(key=key, step=step, value=value):
            entry = models.LoggedMetrics(
                metrics={key: value},
                step=step,
                experiment_id=run.experiment_id,
                run_id=run.id,
                timestamp_utc=pendulum.datetime(2026, 1, 1).add(minutes=at),
            )
            store.log_metrics([entry])
        case _Tune(lr=lr):
            store.log_hyperparams(models.NewHyperParams.from_raw(run.id, run.experiment_id, {"lr": lr}))
        case _Delete():
            store.delete_run(run.id, store.get_or_create_user(models.Principal.unverified("admin")))
        case _:
            assert_never(change)


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(changes=_CHANGES)
@example(changes=[_Log(0, "loss", 3, 1.0), _Log(0, "loss", 1, 0.0)])  # resumed from a checkpoint
def test_a_poll_leaves_every_chart_as_a_page_load_would_draw_it(
    store: SQLLiteStore, changes: list[_Change]
) -> None:
    """
    Whatever changed, no chart is taken for unchanged that is not: the stamps never hide what the data says.
    """
    project = store.create_project(models.NewProject(name="p", description=""))
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id))
    runs = [store.create_run(models.NewRun(experiment_id=experiment.id)) for _ in range(2)]
    screen = _Screen.of(store, experiment.id)
    shown = screen.drawn()
    deleted = set[int]()
    for at, change in enumerate(changes):
        if change.run in deleted:
            continue
        deleted |= {change.run} if isinstance(change, _Delete) else set()
        _apply(store, runs, change, at)

        _, redrawn = screen.poll(shown)
        fresh = screen.drawn()

        for i, body in enumerate(redrawn.bodies):
            changed = shown["p", i].fingerprint != fresh["p", i].fingerprint
            assert (body is not no_update) is changed
        shown = {
            chart: fresh[chart]
            if redrawn.bodies[i] is not no_update
            else panel_data.DrawnFrom(drawn.fingerprint, redrawn.stamps.get(chart, drawn.stamp))
            for i, (chart, drawn) in enumerate(shown.items())
        }


def _logged(store: SQLLiteStore, run: models.Run, key: str, step: int) -> None:
    _apply(store, [run], _Log(0, key, step, 1.0), at=0)


def test_a_poll_reads_only_the_charts_whose_series_were_logged_to(
    store: SQLLiteStore, experiment_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    _logged(store, run, "loss", 0)
    _logged(store, run, "acc", 0)
    screen = _Screen.of(store, experiment_id)
    shown = screen.drawn()
    read: list[frozenset[str] | None] = []
    for method in ("fetch_metrics", "fetch_metric_slices"):  # what the table reads, and what the lines do
        fetch = getattr(store, method)

        def spy(*args: Any, fetch: Callable[..., Any] = fetch, **kwargs: Any) -> Any:  # noqa: ANN401
            read.append(kwargs["keys"])
            return fetch(*args, **kwargs)

        monkeypatch.setattr(store, method, spy)

    assert screen.poll(shown)[0] == {}
    assert read == []

    _logged(store, run, "acc", 1)
    _, redrawn = screen.poll(shown)

    assert [body is not no_update for body in redrawn.bodies] == [False, True, True, False, False]
    # The chart of `acc`, and the one of every metric; not the ones of `loss` alone.
    assert read
    assert all(keys is None or "acc" in keys for keys in read)


def test_a_chart_read_again_for_nothing_is_not_read_by_the_poll_after(
    store: SQLLiteStore, experiment_id: int
) -> None:
    """
    A batch a client sent twice is the same data: the charts stay as they are, and carry on from its stamp.
    """
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    _logged(store, run, "loss", 0)
    screen = _Screen.of(store, experiment_id)
    shown = screen.drawn()
    _logged(store, run, "loss", 0)

    read, redrawn = screen.poll(shown)

    assert read
    assert redrawn.bodies == [no_update] * len(_CHARTS)
    moved_on = {
        at: panel_data.DrawnFrom(drawn.fingerprint, redrawn.stamps.get(at, drawn.stamp))
        for at, drawn in shown.items()
    }
    assert screen.poll(moved_on)[0] == {}
