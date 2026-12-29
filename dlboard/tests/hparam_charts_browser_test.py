"""A sweep's scatter, parallel coordinates and grouped lines draw in the browser, as themed figures (#698, #699)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from dlboard import models
from dlboard.conftest import logged_steps
from dlboard.serve import get_system_data_store
from dlboard.tests.browser_test import view_address

if TYPE_CHECKING:
    from playwright.sync_api import Page

pytestmark = pytest.mark.browser

_LEARNING_RATES = (0.1, 0.01, 0.001)


def test_a_sweep_draws_a_point_per_run_and_a_line_per_run_across_its_hyperparameters(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    store = get_system_data_store()
    project = store.create_project(models.NewProject(name="Sweep Project", description=""))
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id, name="lr sweep"))
    for number, lr in enumerate(_LEARNING_RATES):
        run = store.create_run(models.NewRun(experiment_id=experiment.id, name=f"lr-{lr}"))
        store.log_hyperparams(
            models.NewHyperParams.from_raw(
                run.id, experiment.id, {"lr": lr, "optimizer": ("adam", "sgd")[number % 2]}
            )
        )
        store.log_metrics(logged_steps(run, {"loss": 1.0 / (number + 1)}))
    address = view_address(
        live_server_url,
        experiment.id,
        models.PanelInstance[Any, Any](
            name="Sweep",
            charts=[
                models.ChartInstance(chart_type="scatter", parameters={"x": "lr", "y": "loss"}),
                models.ChartInstance(chart_type="parallel_coordinates", parameters={"metric": "loss"}),
                models.ChartInstance(
                    chart_type="line",
                    parameters={"column": "loss", "x_axis": "step", "group_by": "optimizer"},
                ),
            ],
        ),
    )

    page.goto(address)

    expect(page.locator(".scatterlayer .point")).to_have_count(len(_LEARNING_RATES), timeout=15_000)
    expect(page.locator(".parcoords .axis-title")).to_have_text(["lr", "optimizer", "loss"])
    # The grouped line chart (#699): a legend entry per value, saying how many runs it is the mean of.
    expect(page.locator(".legendtext")).to_have_text(["optimizer=adam (2 runs)", "optimizer=sgd (1 runs)"])
    assert console_errors == []
