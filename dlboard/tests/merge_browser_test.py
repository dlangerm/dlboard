"""Merging from a project's or an experiment's header, in a real browser: it lands on the target, or says why it can't."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pendulum
import pytest
from playwright.sync_api import expect

from dlboard import models
from dlboard.serve import get_system_data_store

if TYPE_CHECKING:
    from collections.abc import Iterator

    from dash import Dash
    from playwright.sync_api import Page

pytestmark = pytest.mark.browser


@pytest.fixture(autouse=True)
def _session_app_is_current(dlboard_app: Dash) -> Iterator[None]:
    with dlboard_app.server.app_context():
        yield


def _merge_into(page: Page, entity_noun: str, target: str) -> None:
    page.get_by_role("button", name=f"Merge into another {entity_noun}").click()
    page.get_by_role("textbox", name=f"The {entity_noun} to merge into").click()
    page.get_by_role("option", name=target).click()
    page.get_by_role("button", name="Merge", exact=True).click()


def test_a_project_merged_from_its_header_lands_on_the_target_with_one_experiment_a_name(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    store = get_system_data_store()
    source, target = (store.create_project(models.NewProject(name="Dup", description="")) for _ in range(2))
    for project in (source, target):
        store.create_experiment(models.NewExperiment(project_id=project.id, name="exp"))
    store.create_experiment(models.NewExperiment(project_id=source.id, name="only-in-source"))

    page.goto(f"{live_server_url}/project/{source.id}")
    _merge_into(page, "project", f"Dup (#{target.id})")

    expect(page).to_have_url(re.compile(rf"/project/{target.id}(\?|$)"))
    expect(page.locator(".experiment-card")).to_have_count(2)
    assert console_errors == []


def test_an_experiment_with_a_running_run_says_why_it_is_not_merged_until_the_run_ends(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    store = get_system_data_store()
    project = store.create_project(models.NewProject(name="Merging Experiments", description=""))
    source = store.create_experiment(models.NewExperiment(project_id=project.id, name="source"))
    target = store.create_experiment(models.NewExperiment(project_id=project.id, name="target"))
    run = store.create_run(models.NewRun(experiment_id=source.id))

    page.goto(f"{live_server_url}/experiment/{source.id}")
    _merge_into(page, "experiment", "target")
    expect(page.get_by_text("still running")).to_be_visible()

    store.finish_run(run.id, models.RunStatus.FINISHED, pendulum.now("UTC"))
    page.get_by_role("button", name="Merge", exact=True).click()

    expect(page).to_have_url(re.compile(rf"/experiment/{target.id}(\?|$)"))
    moved = store.get_run(run.id)
    assert moved is not None
    assert moved.experiment_id == target.id
    assert console_errors == []
