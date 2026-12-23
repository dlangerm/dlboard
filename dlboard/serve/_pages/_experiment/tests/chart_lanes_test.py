"""What a page's first response costs, and what drawing one of its charts does (`_chart_lanes.py`)."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import pendulum
import pytest
from dash import no_update
from dash.exceptions import PreventUpdate

from dlboard import models
from dlboard.conftest import find_all_props, recorded_statements
from dlboard.models import ChartInstance, PanelInstance
from dlboard.plugins.charts.line_chart import LineChart
from dlboard.serve._pages._experiment import _chart_view as chart_view
from dlboard.serve._pages._experiment import _page_edits as edits
from dlboard.serve._pages._experiment import _page_model as page_model
from dlboard.serve._pages._experiment import _page_repository as repo
from dlboard.serve._pages._experiment._chart_lanes import draw_chart
from dlboard.serve._pages._experiment._paging import Paging

if TYPE_CHECKING:
    from collections.abc import Sequence

    from dlboard.plugins.data_stores.sqlite import SQLLiteStore

LineChart.register(allow_override=True)

_CHARTS = 6
_PAGING = Paging().viewing(tab="", open_panels=["p"])
_PER_STEP_TABLES = re.compile(r"\b(from|join)\s+\"?(loggedmetrics|loggedhistogram|artifact)\b", re.IGNORECASE)


def _log(store: SQLLiteStore, experiment_id: int, run_id: int, step: int) -> None:
    store.log_metrics(
        [
            models.LoggedMetrics(
                metrics={f"m{i}": float(i + step) for i in range(_CHARTS)},
                step=step,
                experiment_id=experiment_id,
                run_id=run_id,
                timestamp_utc=pendulum.datetime(2026, 1, 1),
            )
        ]
    )


@pytest.fixture
def run_id(store: SQLLiteStore, experiment_id: int) -> int:
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    _log(store, experiment_id, run.id, step=0)
    return run.id


@pytest.fixture
def page(store: SQLLiteStore, experiment_id: int, run_id: int) -> page_model.BasicExperimentPage:
    """A page of a panel of `_CHARTS` line charts, of a metric each."""
    charts = [
        ChartInstance[Any, Any](chart_type="line", parameters={"metrics": [f"m{i}"], "x_axis": "step"})
        for i in range(_CHARTS)
    ]
    stored = store.get_or_create_page(page_model.BasicExperimentPage, experiment_id=experiment_id)
    store.update_page(
        stored.model_copy(update={"panels": [PanelInstance[Any, Any](name="p", charts=charts)]})
    )
    return repo.load_page(store, repo.ExperimentRef(experiment_id, None))


def _waiting(index: int) -> chart_view.WaitingID:
    return chart_view.WaitingID(type=chart_view.CHART_WAITING.type, panel="p", index=index, wait="w")


def _on_screen(bodies: Sequence[object]) -> edits.ChartsOnScreen:
    """The first panel's charts as the browser holds them: `bodies`, each drawn or still waiting."""

    def held(family: chart_view.ChartPattern) -> list[dict[str, Any]]:
        return find_all_props(bodies, lambda props: _type(props) == family.type)

    prints, stamps = held(chart_view.CHART_FINGERPRINT), held(chart_view.CHART_STAMP)
    return edits.ChartsOnScreen.model_validate(
        {
            "chart_ids": [chart_view.CHART_BODY.of("p", i) for i in range(len(bodies))],
            "fingerprint_ids": [props["id"] for props in prints],
            "fingerprints": [props["children"] for props in prints],
            "stamp_ids": [props["id"] for props in stamps],
            "stamps": [props["children"] for props in stamps],
        }
    )


def _type(props: dict[str, Any]) -> object:
    return props["id"].get("type") if isinstance(props.get("id"), dict) else None


def test_a_page_arrives_with_a_loader_for_each_chart_and_reads_no_history(
    store: SQLLiteStore, page: page_model.BasicExperimentPage
) -> None:
    """The budget of a page's first response: it is as quick however much its charts draw."""
    with recorded_statements(store._engine) as statements:
        area = edits.render_panel_area(store, page, _PAGING)

    waiting = find_all_props(area, lambda props: _type(props) == chart_view.CHART_WAITING.type)
    assert [props["id"]["index"] for props in waiting] == list(range(_CHARTS))
    assert [sql for sql, _ in statements if _PER_STEP_TABLES.search(sql)] == []


def test_drawing_a_chart_reads_what_it_draws_and_nothing_of_its_panels_others(
    store: SQLLiteStore, page: page_model.BasicExperimentPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[frozenset[str] | None] = []
    fetch = store.fetch_metric_slices

    def spy(experiment_id: int, slicing: models.MetricSlicing, **kwargs: Any) -> Any:  # noqa: ANN401
        read.append(kwargs["keys"])
        return fetch(experiment_id, slicing, **kwargs)

    monkeypatch.setattr(store, "fetch_metric_slices", spy)

    body = draw_chart(store, page, _PAGING, _waiting(4))

    [keys] = read
    assert keys is not None
    assert {key for key in keys if key.startswith("m")} == {"m4"}
    assert find_all_props(body, lambda props: props.get("id") == chart_view.CHART_FINGERPRINT.of("p", 4))


@pytest.mark.parametrize("index", [_CHARTS, 99])
def test_a_chart_the_page_no_longer_has_is_not_drawn(
    store: SQLLiteStore, page: page_model.BasicExperimentPage, index: int
) -> None:
    with pytest.raises(PreventUpdate):
        draw_chart(store, page, _PAGING, _waiting(index))


@pytest.mark.parametrize("runs_changed", [False, True])
def test_a_redraw_draws_the_charts_drawn_and_leaves_one_waiting_to_wait(
    store: SQLLiteStore,
    experiment_id: int,
    run_id: int,
    page: page_model.BasicExperimentPage,
    *,
    runs_changed: bool,
) -> None:
    """One waiting is never drawn of a frame read for its neighbours; if the runs changed, it waits anew (`redraw`)."""
    shown = _on_screen(
        [
            draw_chart(store, page, _PAGING, _waiting(0)),
            chart_view.waiting_body(chart_view.ChartTargetData(panel="p", index=1)),
        ]
    )
    _log(store, experiment_id, run_id, step=1)

    redrawn = shown.redraw(store, page, _PAGING, runs_changed=runs_changed)

    drawn, waiting = redrawn.bodies
    assert drawn is not no_update
    if runs_changed:
        assert (
            _type(find_all_props([waiting], lambda props: "id" in props)[0]) == chart_view.CHART_WAITING.type
        )
    else:
        assert waiting is no_update
