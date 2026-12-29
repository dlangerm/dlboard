"""
The navbar's size: dragging its edge resizes it within the bounds `app.py` serves the drag script with, the page beside it
following as it moves, and its run list fills its height.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from dlboard import models
from dlboard.client._rest_api import BasicDlboardAPI
from dlboard.serve._constants import NAVBAR_ID, NAVBAR_RESIZE_HANDLE_ID
from dlboard.serve._pages._experiment._runs_table import NAVBAR_HPARAM_DATATABLE_ID
from dlboard.serve.app import _NAVBAR_WIDTH
from dlboard.tests.browser_test import _log_runs

if TYPE_CHECKING:
    from playwright.sync_api import Page

pytestmark = pytest.mark.browser

_EDGES = """() => {
    const main = document.querySelector('.dl-app-main');
    return [
        document.getElementById('navbar').getBoundingClientRect().right,
        parseFloat(getComputedStyle(main).paddingInlineStart) - parseFloat(getComputedStyle(main).paddingInlineEnd),
    ];
}"""
"""Where the navbar ends, and where the page beside it starts (its padding, less the gap it keeps on either side)."""


def _experiment(live_server_url: str, runs: int = 0) -> models.ExperimentId:
    api = BasicDlboardAPI(live_server_url)
    project = api.create_project(models.NewProject(name="Resize Project", description=""))
    experiment = api.create_experiment(models.NewExperiment(project_id=project.id, name="Resize Experiment"))
    if runs:
        _log_runs(api, experiment.id, runs)
    return experiment.id


@pytest.mark.parametrize(
    ("viewport", "drag_to"),
    [(1280, 400), (1280, 50), (1280, 1230), (3440, 1500), (3440, 3000)],
    ids=[
        "inside the bounds",
        "narrower than the minimum",
        "wider than half",
        "wide screen",
        "wider than half of one",
    ],
)
def test_dragging_the_navbar_edge_resizes_it_within_the_bounds_and_the_page_follows(
    page: Page, live_server_url: str, viewport: int, drag_to: int
) -> None:
    page.set_viewport_size({"width": viewport, "height": 800})
    page.goto(f"{live_server_url}/experiment/{_experiment(live_server_url)}")

    handle = page.locator(f"#{NAVBAR_RESIZE_HANDLE_ID}").bounding_box()
    assert handle is not None
    page.mouse.move(handle["x"] + handle["width"] / 2, handle["y"] + 100)
    page.mouse.down()
    page.mouse.move(drag_to, handle["y"] + 100, steps=5)
    width = _NAVBAR_WIDTH.clamp(drag_to, viewport)
    # Mid-drag, the page has moved with the navbar: neither covers the other nor leaves a gap.
    assert page.evaluate(_EDGES) == pytest.approx([width, width], abs=1)
    page.mouse.up()

    navbar = page.locator(f"#{NAVBAR_ID}").bounding_box()
    assert navbar is not None
    assert navbar["width"] == pytest.approx(width, abs=1)
    assert page.evaluate(_EDGES) == pytest.approx([width, width], abs=1)


def test_a_long_run_list_fills_the_navbar_and_scrolls_inside_its_table(
    page: Page, live_server_url: str
) -> None:
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(f"{live_server_url}/experiment/{_experiment(live_server_url, runs=30)}")
    table = page.locator(f"#{NAVBAR_HPARAM_DATATABLE_ID}")
    expect(table.locator(".ag-row").first).to_be_visible()

    navbar = page.locator(f"#{NAVBAR_ID}").bounding_box()
    grid = table.bounding_box()
    assert navbar is not None
    assert grid is not None
    # Down to the navbar's padding at its foot: not stopped halfway, and not past its end.
    assert navbar["y"] + navbar["height"] - (grid["y"] + grid["height"]) == pytest.approx(16, abs=4)
