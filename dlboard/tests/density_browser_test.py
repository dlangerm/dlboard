"""A page is compact until its viewer chooses comfortable in the account menu, and stays as they chose; its charts follow."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Final

import pendulum
import pytest
from playwright.sync_api import expect

from dlboard import models
from dlboard.serve import get_system_data_store
from dlboard.serve._density import Density
from dlboard.tests.browser_test import view_address

if TYPE_CHECKING:
    from playwright.sync_api import Page

pytestmark = pytest.mark.browser


def _main_padding(page: Page) -> float:
    return page.locator(".dl-app-main").evaluate("main => parseFloat(getComputedStyle(main).paddingRight)")


def test_a_page_is_compact_until_its_viewer_chooses_comfortable_and_stays_as_they_chose(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    account_menu = page.get_by_role("button", name=re.compile("^Account menu"))
    page.goto(live_server_url)
    expect(page.locator("html")).to_have_attribute("data-dl-density", Density.COMPACT)
    compact = _main_padding(page)

    account_menu.click()
    page.get_by_text(Density.COMFORTABLE.capitalize(), exact=True).click()

    expect(page.locator("html")).to_have_attribute("data-dl-density", Density.COMFORTABLE)
    assert _main_padding(page) > compact
    # Stamped before the page paints, not once Dash has drawn it.
    page.reload(wait_until="domcontentloaded")
    assert page.evaluate("document.documentElement.dataset.dlDensity") == Density.COMFORTABLE
    account_menu.click()
    expect(page.get_by_role("radio", name=Density.COMFORTABLE.capitalize())).to_be_checked()
    assert console_errors == []


_PLOTS: Final = {".recharts-surface": 300, ".js-plotly-plot .main-svg": 360}
"""Where each chart draws, a Recharts line chart and a Plotly scatter, and the height its settings give it."""


def _drawn_at(page: Page, scale: float) -> None:
    for plot, height in _PLOTS.items():
        page.wait_for_function(
            "([plot, height]) => Math.abs(document.querySelector(plot)?.getBoundingClientRect().height - height) < 2",
            arg=[plot, height * scale],
        )


def test_a_compact_page_draws_its_charts_two_thirds_as_tall_as_a_comfortable_one(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    store = get_system_data_store()
    project = store.create_project(models.NewProject(name="Density Project", description=""))
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id, name="tall"))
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
    charts = [
        models.ChartInstance(chart_type="line", parameters={"metrics": ["loss"], "x_axis": "step"}),
        models.ChartInstance(chart_type="scatter", parameters={"x": "loss", "y": "acc"}),
    ]
    address = view_address(
        live_server_url, experiment.id, models.PanelInstance[Any, Any](name="Charts", charts=charts)
    )

    page.goto(address)
    _drawn_at(page, 2 / 3)
    page.get_by_role("button", name=re.compile("^Account menu")).click()
    page.get_by_text(Density.COMFORTABLE.capitalize(), exact=True).click()

    _drawn_at(page, 1)
    assert console_errors == []
