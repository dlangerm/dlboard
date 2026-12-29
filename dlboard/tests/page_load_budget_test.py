"""
A hard ceiling on how many server callbacks each page's initial load costs.

Every `_dash-update-component` request is a serial round trip the user waits on before a page is
fully drawn, so this is the regression guard for "performance is paramount": a change that adds
one to a page's load fails here, and one that removes one should lower that page's budget in the
same change. Interval-driven callbacks (the experiment page's live-update poll) aren't part of a
page's load, so they're excluded rather than raced against.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any

import pendulum
import pytest
from pydantic import BaseModel

from dlboard import models
from dlboard.client._rest_api import BasicDlboardAPI
from dlboard.serve import get_system_data_store

if TYPE_CHECKING:
    from dash import Dash
    from playwright.sync_api import Page, Request

pytestmark = pytest.mark.browser


class _Route(StrEnum):
    HOME = "home"
    PROJECT = "project"
    EXPERIMENT = "experiment"
    COMPARISON = "comparison"


PAGE_LOAD_CALLBACK_BUDGET: dict[_Route, int] = {
    _Route.HOME: 2,
    _Route.PROJECT: 5,
    _Route.EXPERIMENT: 7,
    _Route.COMPARISON: 7,
}
"""The most `_dash-update-component` requests each page's initial load may issue. Only ever lower."""


class _CallbackRequest(BaseModel):
    """The two fields of a `_dash-update-component` request body this test reads."""

    output: str
    changedPropIds: list[str] = []  # noqa: N815 -- Dash's own wire name


def _load_callbacks(page: Page, url: str) -> list[str]:
    """Load `url` and return the output ids of every non-interval callback it triggered."""
    outputs: list[str] = []

    def record(request: Request) -> None:
        if "_dash-update-component" not in request.url or request.post_data is None:
            return
        body = _CallbackRequest.model_validate_json(request.post_data)
        if not any(prop.endswith(".n_intervals") for prop in body.changedPropIds):
            outputs.append(body.output)

    page.on("request", record)
    page.goto(url)
    page.wait_for_load_state("networkidle")
    page.remove_listener("request", record)
    return outputs


def test_each_page_load_stays_within_its_callback_budget(
    page: Page, live_server_url: str, dlboard_app: Dash
) -> None:
    api = BasicDlboardAPI(live_server_url)
    project = api.create_project(models.NewProject(name="Budget Project", description=""))
    experiment = api.create_experiment(models.NewExperiment(project_id=project.id, name="Budget Experiment"))
    run = api.create_run(models.NewRun(experiment_id=experiment.id))
    api.log_metric_batch(
        [
            models.LoggedMetrics(
                experiment_id=experiment.id,
                run_id=run.id,
                step=step,
                metrics={"loss": 1.0 / (step + 1)},
                timestamp_utc=pendulum.now("UTC"),
            )
            for step in range(3)
        ]
    )
    with dlboard_app.server.app_context():
        comparison_id = _a_comparison(project.id, run.id)
    urls = {
        _Route.HOME: live_server_url,
        _Route.PROJECT: f"{live_server_url}/project/{project.id}",
        _Route.EXPERIMENT: f"{live_server_url}/experiment/{experiment.id}",
        _Route.COMPARISON: f"{live_server_url}/comparison/{comparison_id}",
    }

    loads = {route: _load_callbacks(page, url) for route, url in urls.items()}

    over_budget = [
        f"{route}: {len(outputs)} > {PAGE_LOAD_CALLBACK_BUDGET[route]}\n  " + "\n  ".join(outputs)
        for route, outputs in loads.items()
        if len(outputs) > PAGE_LOAD_CALLBACK_BUDGET[route]
    ]
    assert not over_budget, "\n".join(over_budget)


def _a_comparison(project_id: models.ProjectId, run_id: models.RunId) -> models.ViewId:
    """A comparison of `run_id`, saved straight to the store: there is no REST route to create one."""
    store = get_system_data_store()
    owner = store.get_or_create_user(models.Principal.unverified("budget-owner"))
    comparison = store.create_comparison(
        models.Page[Any, Any],
        models.NewPage[Any, Any](project_id=project_id, owner_id=owner.id, name="Budget", shared=True),
        frozenset({run_id}),
    )
    return comparison.id
