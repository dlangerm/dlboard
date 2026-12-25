"""A Plotly chart is drawn in the page's colors from the first: Plotly's own white is never shown, not even for a frame."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pendulum
import pytest
from playwright.sync_api import expect

from dlboard import models
from dlboard.client._rest_api import BasicDlboardAPI
from dlboard.client.artifacts.plotly import PlotlyFigure
from dlboard.serve import get_system_data_store
from dlboard.serve._pages._experiment._page_model import BasicExperimentPage

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from dash import Dash
    from playwright.sync_api import Page

pytestmark = pytest.mark.browser

_CHARTS = [
    models.ChartInstance[Any, Any](chart_type="scatter", parameters={"x": "loss", "y": "acc"}),
    models.ChartInstance[Any, Any](chart_type="plotly", parameters={"key": "curve"}),
]
_NOTE_BACKGROUNDS = """
localStorage.setItem("mantine-color-scheme-value", "dark");
window.dlBackgrounds = new Set();
new MutationObserver((changes) => {
    for (const plot of document.querySelectorAll(".js-plotly-plot .main-svg")) {
        window.dlBackgrounds.add(getComputedStyle(plot).backgroundColor);
    }
}).observe(document, { attributes: true, attributeFilter: ["style"], childList: true, subtree: true });
"""
"""What is behind each plot, noted whenever the page changes: a flash is over before a test could look for it."""


@pytest.fixture(autouse=True)
def _session_app_is_current(dlboard_app: Dash) -> Iterator[None]:
    """Read stores off `dlboard_app` in this module's helpers, as `browser_test.py` does."""
    with dlboard_app.server.app_context():
        yield


def test_a_plotly_chart_is_never_white_on_a_dark_page(
    page: Page, live_server_url: str, tmp_path: Path, console_errors: list[str]
) -> None:
    store = get_system_data_store()
    project = store.create_project(models.NewProject(name="Dark Plotly", description=""))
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
    curve = PlotlyFigure.from_figure({"data": [{"type": "scatter", "y": [1, 2]}], "layout": {}}, "curve")
    BasicDlboardAPI(live_server_url).log_artifact_batch([curve.to_artifact(tmp_path, run.id, experiment.id)])
    owner = store.get_or_create_user(models.Principal.unverified("dark"))
    view = store.create_view(
        BasicExperimentPage,
        models.NewPage[Any, Any](
            experiment_id=experiment.id,
            owner_id=owner.id,
            name="Dark",
            panels=[
                models.PanelInstance[Any, Any](name=name, tab=tab, charts=_CHARTS)
                for name, tab in (("First", ""), ("Closed", ""), ("Elsewhere", "Other"))
            ],
        ),
    )
    page.add_init_script(_NOTE_BACKGROUNDS)

    page.goto(f"{live_server_url}/experiment/{experiment.id}?view={view.id}")
    drawn = page.locator(".js-plotly-plot .scatterlayer .trace")
    expect(drawn).to_have_count(len(_CHARTS))
    page.get_by_text("Closed", exact=True).first.click()
    expect(drawn).to_have_count(2 * len(_CHARTS))
    page.get_by_role("tab", name="Other").click()
    page.get_by_text("Elsewhere", exact=True).first.click()
    expect(drawn).to_have_count(len(_CHARTS))

    assert page.evaluate("[...window.dlBackgrounds]") == ["rgba(0, 0, 0, 0)"]
    assert console_errors == []
