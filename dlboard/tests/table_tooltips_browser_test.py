"""A table says in a tooltip what a cell cut off: the table chart's cells, and the run table's names."""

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

_LONG = "a-very-long-optimizer-configuration-name-that-no-narrow-column-can-show-whole"
_RUN = "a-run-whose-name-is-far-too-long-for-the-sidebar-to-show-in-one-go"


def test_a_cut_off_cell_says_what_it_holds_in_a_tooltip_and_one_that_shows_it_all_has_none(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    store = get_system_data_store()
    project = store.create_project(models.NewProject(name="Tooltip Project", description=""))
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id, name="tooltips"))
    run = store.create_run(models.NewRun(experiment_id=experiment.id, name=_RUN))
    store.log_hyperparams(models.NewHyperParams.from_raw(run.id, experiment.id, {"optim": _LONG, "seed": 1}))
    store.log_metrics(logged_steps(run, {"loss": 0.5}))
    table = models.ChartInstance[Any, Any](
        chart_type="table",
        parameters={"show_metrics": ["loss"], "show_hparams": ["optim", "seed"], "width": 360},
    )
    address = view_address(
        live_server_url, experiment.id, models.PanelInstance[Any, Any](name="Table", charts=[table])
    )

    page.goto(address)

    chart = page.locator(".dl-table-chart")
    cut_off = chart.locator(".ag-cell[col-id='hparam__optim']")
    expect(cut_off).to_be_visible()
    cut_off.hover()
    expect(page.locator(".ag-tooltip")).to_have_text(_LONG)
    chart.locator(".ag-cell[col-id='hparam__seed']").hover()
    expect(page.locator(".ag-tooltip")).to_have_count(0)

    page.locator(".dl-run-table .ag-cell[col-id='run_name']").first.hover()
    expect(page.locator(".ag-tooltip")).to_have_text(_RUN)
    assert console_errors == []
