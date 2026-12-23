"""What a page's first response costs, and what drawing one of its charts does (`_chart_lanes.py`)."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import pendulum
import pytest
from dash import NoUpdate, no_update

from dlboard import models
from dlboard.conftest import find_all_props, recorded_statements
from dlboard.models import ChartInstance, PanelInstance
from dlboard.plugins.charts.line_chart import LineChart
from dlboard.serve._pages._experiment import _chart_view as chart_view
from dlboard.serve._pages._experiment import _page_edits as edits
from dlboard.serve._pages._experiment import _page_model as page_model
from dlboard.serve._pages._experiment import _page_repository as repo
from dlboard.serve._pages._experiment._chart_lanes import draw_charts
from dlboard.serve._pages._experiment._paging import Paging
from dlboard.serve._pages._experiment._panel_data import drawn_paging
from dlboard.serve._pages._experiment._panel_view import render_panel_content

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from dash.development.base_component import Component

    from dlboard.plugins.data_stores.sqlite import SQLLiteStore

LineChart.register(allow_override=True)

_CHARTS = 6
_PAGING = Paging().viewing(tab="", open_panels=["p"])
_PER_STEP_TABLES = re.compile(r"\"(Underlying(Metric|Histogram)TableEntry|Artifact)\"")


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


def _drawn(store: SQLLiteStore, page: page_model.BasicExperimentPage, index: int) -> list[Component]:
    [body] = draw_charts(store, page, _PAGING, [_waiting(index)]).values()
    assert not isinstance(body, NoUpdate)
    return body


def _on_screen(bodies: Sequence[list[Component]]) -> edits.ChartsOnScreen:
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


def _type(props: dict[str, Any]) -> str | None:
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


def test_a_panels_charts_are_read_together_and_nothing_of_its_others(
    store: SQLLiteStore, page: page_model.BasicExperimentPage
) -> None:
    """However many of a panel's charts are asked for, the database is asked as often as for one of them."""

    def reads_of(*indexes: int) -> list[str]:
        with recorded_statements(store._engine) as statements:
            drawn = draw_charts(store, page, _PAGING, [_waiting(i) for i in indexes])
        assert _fingerprints(drawn.values()) == [chart_view.CHART_FINGERPRINT.of("p", i) for i in indexes]
        return [f"{sql} {parameters}" for sql, parameters in statements if _PER_STEP_TABLES.search(sql)]

    some = reads_of(1, 4)

    assert len(some) == len(reads_of(*range(_CHARTS))) == len(reads_of(4))
    assert [name for name in (f"m{i}" for i in range(_CHARTS)) if any(name in read for read in some)] == [
        "m1",
        "m4",
    ]


def _fingerprints(bodies: Iterable[list[Component] | NoUpdate]) -> list[dict[str, Any]]:
    """Which charts of `bodies` were drawn."""
    came = [body for body in bodies if not isinstance(body, NoUpdate)]
    held = find_all_props(came, lambda props: _type(props) == chart_view.CHART_FINGERPRINT.type)
    return [props["id"] for props in held]


@pytest.mark.parametrize("gone", [_CHARTS, 99])
def test_a_chart_the_page_no_longer_has_is_not_drawn_and_those_asked_for_with_it_are(
    store: SQLLiteStore, page: page_model.BasicExperimentPage, gone: int
) -> None:
    drawn = draw_charts(store, page, _PAGING, [_waiting(gone), _waiting(0)])

    assert drawn[_waiting(gone)] is no_update
    assert _fingerprints(drawn.values()) == [chart_view.CHART_FINGERPRINT.of("p", 0)]


@pytest.mark.parametrize("runs_changed", [False, True])
def test_a_redraw_draws_the_charts_drawn_and_leaves_one_waiting_to_wait(
    store: SQLLiteStore,
    experiment_id: int,
    run_id: int,
    page: page_model.BasicExperimentPage,
    *,
    runs_changed: bool,
) -> None:
    """
    One waiting is never drawn of a frame read for its neighbours; if the runs changed, it waits anew
    (`redraw`).
    """
    shown = _on_screen(
        [
            _drawn(store, page, 0),
            [chart_view.waiting_body(chart_view.ChartTargetData(panel="p", index=1))],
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


def _drawn_as(components: Sequence[Component] | Component) -> list[str]:
    """What each chart, drawn or to come, says it is `drawn_as`."""
    held = find_all_props(components, lambda props: "data-dl-drawn-as" in props)
    return [props["data-dl-drawn-as"] for props in held]


def test_a_chart_drawn_says_it_is_what_its_place_asks_for_until_what_it_is_drawn_as_changes(
    store: SQLLiteStore, experiment_id: int, run_id: int, page: page_model.BasicExperimentPage
) -> None:
    """
    How the browser knows a chart it kept is the one a place wants, and never puts back one that would look
    different.
    """

    def asked(of: page_model.BasicExperimentPage, paging: Paging = _PAGING) -> list[str]:
        shown = drawn_paging(store, of, paging)
        return _drawn_as(render_panel_content(of.drawn().panels[0], shown))

    before = asked(page)
    assert len(set(before)) == _CHARTS
    assert _drawn_as(_drawn(store, page, 2)) == [before[2]]

    _log(store, experiment_id, store.create_run(models.NewRun(experiment_id=experiment_id)).id, step=0)
    assert set(asked(page)).isdisjoint(before)
    just_the_first = _PAGING.with_focus(run_id)
    assert asked(page, just_the_first) == before

    [panel] = page.panels
    edited = ChartInstance[Any, Any](chart_type="line", parameters={"metrics": ["m2"], "x_axis": "epoch"})
    panels = [panel.model_copy(update={"charts": [*panel.charts[:2], edited, *panel.charts[3:]]})]
    after = asked(page.model_copy(update={"panels": panels}), just_the_first)
    assert [i for i, (was, now) in enumerate(zip(before, after, strict=True)) if was != now] == [2]
