"""What a chart says under its plot is clear of the plot, the title of its x axis included."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pendulum
import pytest

from dlboard import models
from dlboard.serve import get_system_data_store
from dlboard.tests.browser_test import view_address

if TYPE_CHECKING:
    from playwright.sync_api import Page

pytestmark = pytest.mark.browser


@pytest.fixture(autouse=True)
def _one_bar_a_chart(monkeypatch: pytest.MonkeyPatch) -> None:
    """So that a bar chart has something to say."""
    monkeypatch.setenv("DLBOARD_MAX_BARS", "1")


@pytest.mark.parametrize(
    ("chart", "note"),
    [
        pytest.param(
            models.ChartInstance[Any, Any](
                chart_type="line",
                parameters={"metrics": ["acc", "loss"], "x_axis": "step", "max_metrics": 1},
            ),
            "1 more metrics not drawn",
            id="line",
        ),
        pytest.param(
            models.ChartInstance[Any, Any](
                chart_type="bar", parameters={"metrics": ["loss"], "x_axis": "step", "aggregation": "mean"}
            ),
            "1 of 3 bars shown",
            id="bar",
        ),
    ],
)
def test_a_note_under_a_chart_is_clear_of_the_title_of_its_x_axis(
    page: Page,
    live_server_url: str,
    console_errors: list[str],
    chart: models.ChartInstance[Any, Any],
    note: str,
) -> None:
    store = get_system_data_store()
    project = store.create_project(
        models.NewProject(name=f"Notes under a {chart.chart_type}", description="")
    )
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id))
    run = store.create_run(models.NewRun(experiment_id=experiment.id))
    store.log_metrics(
        models.LoggedMetrics(
            metrics={"loss": 1.0 / (step + 1), "acc": step / 3},
            step=step,
            experiment_id=experiment.id,
            run_id=run.id,
            timestamp_utc=pendulum.now("UTC"),
        )
        for step in range(3)
    )
    address = view_address(
        live_server_url, experiment.id, models.PanelInstance[Any, Any](name="Charts", charts=[chart])
    )

    page.goto(address)
    title = page.locator(".dl-panel-body .recharts-surface text", has_text="step").bounding_box()
    said = page.locator(".dl-panel-body").get_by_text(note).bounding_box()

    assert title is not None
    assert said is not None
    assert said["y"] >= title["y"] + title["height"]
    assert console_errors == []
