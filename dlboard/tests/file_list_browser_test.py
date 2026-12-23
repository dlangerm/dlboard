"""A file list too long to send whole, read a block at a time as it is paged, sorted and filtered."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from dlboard import models
from dlboard.plugins.charts import file_list
from dlboard.serve import get_system_data_store
from dlboard.serve._pages._experiment._page_model import BasicExperimentPage

if TYPE_CHECKING:
    from collections.abc import Iterator

    from dash import Dash
    from playwright.sync_api import Page

pytestmark = pytest.mark.browser


@pytest.fixture(autouse=True)
def _session_app_is_current(dlboard_app: Dash) -> Iterator[None]:
    """Read stores off `dlboard_app` in this module's helpers, as `browser_test.py` does."""
    with dlboard_app.server.app_context():
        yield


def _list_of(live_server_url: str, files: int) -> str:
    """The address of a view of one list of `files` checkpoints a run logged, one a step, the last with the best score."""
    store = get_system_data_store()
    project = store.create_project(models.NewProject(name=f"Files {time.monotonic_ns()}", description=""))
    experiment = store.create_experiment(models.NewExperiment(project_id=project.id, name="kept every one"))
    run = store.create_run(models.NewRun(experiment_id=experiment.id, name="saver"))
    store.log_artifact_refs(
        models.Artifact(
            key=f"checkpoints/epoch-{step}.ckpt",
            fname=f"epoch-{step}.ckpt",
            run_id=run.id,
            experiment_id=experiment.id,
            step=step,
            ref=f"file:///{step}.ckpt",
            tags={models.FILE_KIND_TAG: "checkpoint", "score": step / files},
        )
        for step in range(files)
    )
    owner = store.get_or_create_user(models.Principal.unverified("files"))
    panel = models.PanelInstance[Any, Any](
        name="Files",
        charts=[models.ChartInstance(chart_type="files", parameters={"key_prefix": "checkpoints/"})],
    )
    view = store.create_view(
        BasicExperimentPage,
        models.NewPage[Any, Any](
            experiment_id=experiment.id, owner_id=owner.id, name="Files", panels=[panel]
        ),
    )
    return f"{live_server_url}/experiment/{experiment.id}?view={view.id}"


def test_a_long_list_is_paged_sorted_and_filtered_over_every_file(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    files = file_list._ROWS_SENT + 100
    page.goto(_list_of(live_server_url, files))

    links = page.locator(".dl-file-list .ag-cell a")
    expect(links).to_have_text([f"epoch-{step}.ckpt" for step in range(10)], timeout=15_000)
    expect(page.locator(".dl-file-list .ag-paging-row-summary-panel")).to_contain_text(f"1 to 10 of {files}")

    page.locator(".dl-file-list [aria-label='Last Page']").click()
    expect(links).to_have_text([f"epoch-{step}.ckpt" for step in range(files - 10, files)])

    score = page.locator(".dl-file-list .ag-header-cell[col-id=score]")
    score.click()
    score.click()
    expect(links.first).to_have_text(f"epoch-{files - 1}.ckpt")

    page.locator(".dl-file-list .ag-header-cell[col-id=file] .ag-header-cell-filter-button").click()
    page.get_by_role("textbox", name="Filter Value").fill("EPOCH-59")
    expect(links).to_have_text(
        [f"epoch-{step}.ckpt" for step in (*range(599, 589, -1), 59) if step < files][:10]
    )
    assert console_errors == []
