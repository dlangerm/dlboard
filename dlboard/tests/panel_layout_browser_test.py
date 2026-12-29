"""A panel's layout in a real browser: a new panel fills the width with as many charts a row as fit (#970)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pendulum
import pytest
from playwright.sync_api import expect

from dlboard import models
from dlboard.client._rest_api import BasicDlboardAPI
from dlboard.conftest import experiment_on
from dlboard.tests.browser_test import _auto_generate_charts, _create_project_and_experiment

if TYPE_CHECKING:
    from playwright.sync_api import Page

pytestmark = pytest.mark.browser

# Not a family (`metric_families`): no digits, and two parts deep, so a chart each.
_KEYS = [f"loss/{part}" for part in ("total", "ce", "kl", "aux", "reg", "recon")]


@pytest.mark.parametrize(("viewport", "per_row"), [(1920, 3), (3440, 6)])
def test_an_auto_generated_panel_fills_the_width_with_as_many_charts_as_fit(
    page: Page, live_server_url: str, console_errors: list[str], viewport: int, per_row: int
) -> None:
    page.set_viewport_size({"width": viewport, "height": 1000})
    _create_project_and_experiment(page, live_server_url, f"Fill {viewport}")
    page.locator(".experiment-card").click()
    experiment_id = experiment_on(page)
    api = BasicDlboardAPI(live_server_url)
    run = api.create_run(models.NewRun(experiment_id=experiment_id))
    api.log_metric_batch(
        [
            models.LoggedMetrics(
                experiment_id=experiment_id,
                run_id=run.id,
                step=step,
                metrics=dict.fromkeys(_KEYS, 1.0 / (step + 1)),
                timestamp_utc=pendulum.now("UTC"),
            )
            for step in range(3)
        ]
    )
    page.reload()
    _auto_generate_charts(page)

    charts = page.locator(".dl-chart-item")
    expect(charts).to_have_count(len(_KEYS))
    boxes: list[dict[str, float]] = charts.evaluate_all(
        "items => items.map((item) => item.getBoundingClientRect().toJSON())"
    )
    first_row = [box for box in boxes if box["top"] == boxes[0]["top"]]
    assert len(first_row) == per_row
    assert {round(box["width"]) for box in boxes} == {round(boxes[0]["width"])}
    assert boxes[0]["width"] >= models.FILL_MIN_CHART_WIDTH
    assert console_errors == []
