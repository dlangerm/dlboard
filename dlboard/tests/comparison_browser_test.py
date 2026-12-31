"""A comparison in a real browser: runs of two experiments in one chart, taken out of it, hidden from it, and its copy."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, NamedTuple, cast

import pandas as pd
import pendulum
import pytest
from playwright.sync_api import expect

from dlboard import models
from dlboard._identity import resolve_username
from dlboard.models import ChartInstance, PanelInstance
from dlboard.plugins.charts.line_chart import LineChart
from dlboard.serve import get_system_data_store
from dlboard.serve._pages._experiment._ids import METRIC_CONTENT_ID
from dlboard.serve._pages._experiment._page_model import BasicExperimentPage
from dlboard.serve._pages._experiment._run_compare import COMPARE_GRID_ID
from dlboard.tests.browser_test import _CURVES, _hover_names_until, _shared_soon

if TYPE_CHECKING:
    from playwright.sync_api import Page

pytestmark = pytest.mark.browser

_ROWS = "#comparison-members-grid .ag-center-cols-container .ag-row"
_CHECKBOX = ".ag-selection-checkbox input"


class _Comparison(NamedTuple):
    id: models.ViewId
    project_id: models.ProjectId
    run_ids: list[models.RunId]


def _a_shared_comparison_of_two_experiments(name: str) -> _Comparison:
    """A project's "baseline" and "sweep", each with a run called "fluffy", compared in a loss chart by someone else."""
    store = get_system_data_store()
    project = store.create_project(models.NewProject(name=name, description=""))
    run_ids: list[models.RunId] = []
    for offset, experiment_name in enumerate(("baseline", "sweep")):
        experiment = store.create_experiment(
            models.NewExperiment(project_id=project.id, name=experiment_name)
        )
        run = store.create_run(models.NewRun(experiment_id=experiment.id, name="fluffy"))
        store.log_metrics(
            models.LoggedMetrics(
                metrics={"loss": 1.0 / (step + 1 + offset)},
                step=step,
                experiment_id=experiment.id,
                run_id=run.id,
                timestamp_utc=pendulum.now("UTC"),
            )
            for step in range(3)
        )
        run_ids.append(run.id)
    owner = store.get_or_create_user(models.Principal.unverified("owner"))
    LineChart.register(allow_override=True)
    panel = PanelInstance[pd.DataFrame, object](
        name="loss",
        charts=[ChartInstance(chart_type=LineChart.name, parameters={"column": "loss", "x_axis": "step"})],
    )
    created = store.create_comparison(
        BasicExperimentPage,
        models.NewPage[Any, Any](
            project_id=project.id, owner_id=owner.id, name="Sweep vs baseline", shared=True, panels=[panel]
        ),
        frozenset(run_ids),
    )
    return _Comparison(created.id, project.id, run_ids)


def test_a_comparison_draws_runs_of_two_experiments_in_one_chart_with_names_that_say_whose_they_are(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    comparison = _a_shared_comparison_of_two_experiments("Overlaid Project")

    page.goto(f"{live_server_url}/comparison/{comparison.id}")

    expect(page.get_by_role("heading", name="Sweep vs baseline")).to_be_visible()
    expect(page.get_by_text("Your edits save to a copy of your own")).to_be_visible()
    expect(page.locator(_ROWS)).to_have_count(2)
    expect(page.locator(_CURVES)).to_have_count(2)
    _hover_names_until(page, sorted, ["baseline / fluffy", "sweep / fluffy"])
    assert console_errors == []


def test_a_run_taken_out_of_a_shared_comparison_leaves_its_chart_and_forks_nothing(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    comparison = _a_shared_comparison_of_two_experiments("Removed Project")
    page.goto(f"{live_server_url}/comparison/{comparison.id}")
    expect(page.locator(_CURVES)).to_have_count(2)

    page.locator(_ROWS).first.locator(_CHECKBOX).check()
    page.locator("#run-list-bar-comparison").get_by_role("button", name="More actions").click()
    page.get_by_role("menuitem", name="Remove from comparison").click()

    expect(page.locator(_ROWS)).to_have_count(1)
    expect(page.locator(_CURVES)).to_have_count(1)
    assert page.url.endswith(
        f"/comparison/{comparison.id}"
    )  # not forked: the runs of a shared one are any editor's
    store = get_system_data_store()
    assert [run.id for run in store.comparison_runs(comparison.id)] == [comparison.run_ids[0]] or [
        run.id for run in store.comparison_runs(comparison.id)
    ] == [comparison.run_ids[1]]
    assert console_errors == []


def test_hiding_a_run_is_the_viewers_own_and_saves_no_copy_of_a_shared_comparison(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    comparison = _a_shared_comparison_of_two_experiments("Hidden Project")
    page.goto(f"{live_server_url}/comparison/{comparison.id}")
    expect(page.locator(_CURVES)).to_have_count(2)
    # The mark goes with the element: the panels are not drawn again for a run hidden, just its charts (#616).
    panels = page.locator(f"#{METRIC_CONTENT_ID} > *").first
    panels.evaluate("el => el.setAttribute('data-marker', 'untouched')")

    page.locator(_ROWS).first.get_by_role("button", name=re.compile(r"^Hide")).click()

    expect(page.locator(_CURVES)).to_have_count(1)
    assert panels.get_attribute("data-marker") == "untouched"
    expect(page.locator(_ROWS)).to_have_count(2)
    expect(page.get_by_text("1 hidden")).to_be_visible()
    expect(page).to_have_url(re.compile(rf"/comparison/{comparison.id}\?.*hidden="))  # a link carries it
    original = get_system_data_store().get_view(BasicExperimentPage, comparison.id)
    assert original is not None
    assert cast("BasicExperimentPage", original).document.excluded_runs == []
    page.reload()  # and so does a reload
    expect(page.locator(_CURVES)).to_have_count(1)
    assert console_errors == []


def test_a_panel_edit_of_someone_elses_comparison_saves_a_copy_of_your_own_that_keeps_what_you_hid(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    comparison = _a_shared_comparison_of_two_experiments("Forked Project")
    page.goto(f"{live_server_url}/comparison/{comparison.id}")
    page.locator(_ROWS).first.locator(".dl-eye").click()
    expect(page.locator(_CURVES)).to_have_count(1)

    page.locator(".dl-panel-item-header").first.hover()
    page.get_by_role("button", name="Panel actions").first.click()
    page.get_by_role("menuitem", name="Rename panel…").click()
    page.get_by_role("textbox", name="Panel name", exact=True).fill("renamed")
    page.get_by_role("button", name="Save", exact=True).click()

    # The edit branched into a copy of the viewer's own, which the page then follows to, still hiding the same run.
    expect(page).to_have_url(re.compile(rf"/comparison/(?!{comparison.id}[?]|{comparison.id}$)\d+.*hidden="))
    expect(page.get_by_role("heading", name="My comparison")).to_be_visible()
    expect(page.locator(_ROWS)).to_have_count(2)
    expect(page.locator(_CURVES)).to_have_count(1)
    assert console_errors == []


def test_every_run_pinned_in_a_colour_is_added_to_a_shared_comparison_by_anyone_who_can_edit_it(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    comparison = _a_shared_comparison_of_two_experiments("Added Project")
    store = get_system_data_store()
    (experiment,) = (e for e in store.get_experiments(comparison.project_id) if e.name == "baseline")
    red, green = (
        store.create_run(models.NewRun(experiment_id=experiment.id, name=name)).id
        for name in ("red-one", "green-one")
    )
    pinner = store.get_or_create_user(models.Principal.unverified("pinner")).id
    store.pin_runs(pinner, frozenset({red}), models.PinColor.RED)
    store.pin_runs(pinner, frozenset({green}), models.PinColor.GREEN)
    page.goto(f"{live_server_url}/comparison/{comparison.id}")
    expect(page.locator(_ROWS)).to_have_count(2)

    page.get_by_role("button", name="Add runs").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("checkbox", name="Pinned red").locator("xpath=following-sibling::label").click()
    expect(dialog.get_by_text("1 run pinned in these colours")).to_be_visible()
    dialog.get_by_role("button", name="Add pinned runs").click()

    expect(page.get_by_text("Added 1 run.")).to_be_visible()
    expect(dialog).to_be_hidden()
    expect(page.locator(_ROWS)).to_have_count(3)
    expect(page.locator(_ROWS).filter(has_text="red-one")).to_have_count(1)
    expect(page.locator(_ROWS).filter(has_text="green-one")).to_have_count(0)

    # Added again, there is nothing to add: the dialog stays, for another colour to be picked.
    page.get_by_role("button", name="Add runs").click()
    dialog.get_by_role("button", name="Add pinned runs").click()
    expect(page.get_by_text("Those runs are already in it.")).to_be_visible()
    expect(dialog).to_be_visible()
    assert page.url.endswith(
        f"/comparison/{comparison.id}"
    )  # the runs of a shared comparison are any editor's: no copy
    assert {run.name for run in store.comparison_runs(comparison.id)} == {"fluffy", "red-one"}
    assert console_errors == []


def test_the_header_eye_hides_and_shows_every_run_and_the_bar_pins_the_selected_ones_of_a_comparison(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    comparison = _a_shared_comparison_of_two_experiments("Bar Project")
    page.goto(f"{live_server_url}/comparison/{comparison.id}")
    rows = page.locator(_ROWS)
    bar = page.locator("#run-list-bar-comparison")
    expect(rows).to_have_count(2)
    expect(page.locator(_CURVES)).to_have_count(2)
    rows.nth(0).locator(_CHECKBOX).check()
    rows.nth(1).locator(_CHECKBOX).check()

    header = page.locator("#comparison-members-grid .ag-header")
    header.get_by_role("button", name="Hide every run listed").click()
    expect(page.locator(_CURVES)).to_have_count(0)
    expect(page.get_by_text("2 · 2 hidden")).to_be_visible()
    header.get_by_role("button", name="Show every run listed").click()
    expect(page.locator(_CURVES)).to_have_count(2)
    # The runs stayed selected through both, so the bar acts on them.
    bar.get_by_role("button", name="Pin", exact=True).click()
    page.get_by_role("menuitem", name="Pin green").click()
    expect(rows.nth(0).locator(".dl-pins .dl-icon-pin:not(.dl-pin-ghost)")).to_have_count(1)
    expect(rows.nth(1).locator(".dl-pins .dl-icon-pin:not(.dl-pin-ghost)")).to_have_count(1)
    assert console_errors == []


def test_a_comparisons_runs_are_listed_in_the_sidebar_with_the_experiment_each_is_of(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    comparison = _a_shared_comparison_of_two_experiments("Sidebar Project")

    page.goto(f"{live_server_url}/comparison/{comparison.id}")

    expect(page.locator(_ROWS)).to_have_count(2)
    expect(page.locator(_ROWS).filter(has_text="baseline")).to_have_count(1)
    expect(page.locator(_ROWS).filter(has_text="sweep")).to_have_count(1)
    expect(page.get_by_role("button", name="Add runs")).to_be_visible()
    # A link to one of them goes to the run in its own experiment.
    page.locator(_ROWS).filter(has_text="sweep").get_by_role("link", name="fluffy").click()
    expect(page).to_have_url(re.compile(r"/experiment/\d+\?run=\d+"))
    expect(page.locator("#focus-banner")).to_contain_text("fluffy")
    assert console_errors == []


def test_the_columns_picker_adds_a_metric_of_its_experiments_to_the_list_and_saves_it_in_a_copy(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    comparison = _a_shared_comparison_of_two_experiments("Columns Project")
    page.goto(f"{live_server_url}/comparison/{comparison.id}")
    expect(page.locator(_ROWS)).to_have_count(2)
    # Asked for nothing yet, so nothing was written: the page is still the shared comparison, not a copy of it.
    expect(page).to_have_url(re.compile(rf"/comparison/{comparison.id}$"))

    page.locator("#comparison-columns-toggle").click()
    page.locator("#comparison-col-select").click()
    page.get_by_role("option", name="loss").click()
    page.locator("#comparison-confirm-cols").click()

    # The comparison is another's: the edit is saved to a copy of the viewer's own, which the page goes to.
    expect(page).not_to_have_url(re.compile(rf"/comparison/{comparison.id}$"))
    grid = page.locator("#comparison-members-grid")
    expect(grid.get_by_role("columnheader", name="loss")).to_be_visible()
    expect(grid.locator(".ag-center-cols-container .ag-row")).to_have_count(2)
    page.reload()
    expect(grid.get_by_role("columnheader", name="loss")).to_be_visible()
    assert console_errors == []


def test_the_columns_picker_changes_the_list_of_a_comparison_of_your_own_in_place(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    shared = _a_shared_comparison_of_two_experiments("Own Columns Project")
    store = get_system_data_store()
    me = store.get_or_create_user(models.Principal.unverified(resolve_username())).id
    mine = store.create_comparison(
        BasicExperimentPage,
        models.NewPage[Any, Any](project_id=shared.project_id, owner_id=me, name="mine", panels=[]),
        frozenset(shared.run_ids),
    )
    page.goto(f"{live_server_url}/comparison/{mine.id}")
    grid = page.locator("#comparison-members-grid")
    expect(grid.locator(".ag-center-cols-container .ag-row")).to_have_count(2)

    page.locator("#comparison-columns-toggle").click()
    page.locator("#comparison-col-select").click()
    page.get_by_role("option", name="loss").click()
    page.locator("#comparison-confirm-cols").click()

    expect(grid.get_by_role("columnheader", name="loss")).to_be_visible()
    expect(page).to_have_url(re.compile(rf"/comparison/{mine.id}$"))  # saved in place: nothing to copy
    saved = store.get_view(BasicExperimentPage, mine.id)
    assert saved is not None
    assert cast("BasicExperimentPage", saved).document.hparam_columns == ["loss"]
    assert console_errors == []


def test_a_comparison_of_your_own_is_shared_by_its_switch_and_anyone_elses_says_whether_it_is(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    shared = _a_shared_comparison_of_two_experiments("Sharing Comparison Project")
    store = get_system_data_store()
    me = store.get_or_create_user(models.Principal.unverified(resolve_username())).id
    mine = store.create_comparison(
        BasicExperimentPage,
        models.NewPage[Any, Any](project_id=shared.project_id, owner_id=me, name="mine", panels=[]),
        frozenset(shared.run_ids),
    )
    page.goto(f"{live_server_url}/comparison/{shared.id}")
    expect(
        page.get_by_text("Shared with the project", exact=True)
    ).to_be_visible()  # someone else's: no switch
    switch = page.get_by_role("switch", name="Share this comparison with the project")
    expect(switch).to_have_count(0)

    page.goto(f"{live_server_url}/comparison/{mine.id}")
    expect(switch).not_to_be_checked()
    switch.check(force=True)
    expect(switch).to_be_checked()
    assert _shared_soon(page, mine.id)
    assert console_errors == []


def test_ctrl_k_finds_the_comparisons_the_viewer_may_see_and_only_those(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    seed = _a_shared_comparison_of_two_experiments("Palette Project")
    store = get_system_data_store()
    owner = store.get_or_create_user(models.Principal.unverified("owner")).id
    # Named for what is searched, and for nothing else the whole suite's many projects have in them: the palette lists a few.
    visible, private = (
        store.create_comparison(
            BasicExperimentPage,
            models.NewPage[Any, Any](
                project_id=seed.project_id, owner_id=owner, name=name, shared=shared, panels=[]
            ),
            frozenset(seed.run_ids),
        )
        for name, shared in (("palette-needle-open", True), ("palette-needle-closed", False))
    )

    page.goto(live_server_url)
    expect(page.get_by_role("heading", name="Projects")).to_be_visible()
    page.keyboard.press("Control+K")
    search = page.locator("#jump-select")
    expect(search).to_be_focused()
    search.press_sequentially("palette-needle")

    # Another person's private comparison is not the viewer's to open, so it is not offered.
    option = page.get_by_role("option", name="palette-needle-open (comparison)")
    expect(option).to_be_visible()
    expect(page.get_by_role("option", name=f"{private.name} (comparison)")).to_have_count(0)
    option.click()

    expect(page).to_have_url(f"{live_server_url}/comparison/{visible.id}")
    assert console_errors == []


def test_ctrl_k_finds_an_experiment_of_a_project_past_the_first_fifty(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    """The palette lists a few options, but searches every one: a project's place in the list does not hide its experiments."""
    store = get_system_data_store()
    for number in range(60):
        project = store.create_project(models.NewProject(name=f"palette-filler-{number}", description=""))
        store.create_experiment(
            models.NewExperiment(project_id=project.id, name=f"palette-filler-run-{number}")
        )
    last = store.create_experiment(
        models.NewExperiment(
            project_id=store.create_project(models.NewProject(name="palette-last", description="")).id,
            name="palette-needle-last",
        )
    )

    page.goto(live_server_url)
    expect(page.get_by_role("heading", name="Projects")).to_be_visible()
    page.keyboard.press("Control+K")
    page.locator("#jump-select").press_sequentially("palette-needle-last")
    page.get_by_role("option", name="palette-needle-last").click()

    expect(page).to_have_url(f"{live_server_url}/experiment/{last.id}")
    assert console_errors == []


def test_a_comparison_follows_what_is_logged_to_any_of_its_experiments_without_a_reload(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    """The live poll watches every experiment a comparison draws, and redraws the chart a new step lands in (#497)."""
    comparison = _a_shared_comparison_of_two_experiments("Live Comparison Project")
    page.goto(f"{live_server_url}/comparison/{comparison.id}")
    expect(page.locator(_CURVES)).to_have_count(2)
    expect(page.get_by_text("Live", exact=True)).to_be_visible()
    fingerprint = page.locator('[id*="chart-fingerprint"]').first
    drawn = fingerprint.text_content()
    assert drawn

    sweep = comparison.run_ids[1]
    store = get_system_data_store()
    run = store.get_run(sweep)
    assert run is not None
    store.log_metrics(
        [
            models.LoggedMetrics(
                metrics={"loss": 0.01},
                step=3,
                experiment_id=run.experiment_id,
                run_id=sweep,
                timestamp_utc=pendulum.now("UTC"),
            )
        ]
    )

    # The poll runs every 2 s in these tests (`dlboard/tests/conftest.py`): comfortably more than a cycle.
    expect(fingerprint).not_to_have_text(drawn, timeout=8000)
    expect(page.locator(_CURVES)).to_have_count(2)
    assert console_errors == []


def test_the_runs_of_a_comparison_are_diffed_across_experiments_and_the_link_reopens_it(
    page: Page, live_server_url: str, console_errors: list[str]
) -> None:
    """The A/B diff of a comparison's runs reads each from its own experiment, and names them by it (#497)."""
    comparison = _a_shared_comparison_of_two_experiments("Diffed Comparison Project")
    page.goto(f"{live_server_url}/comparison/{comparison.id}")
    expect(page.locator(_ROWS)).to_have_count(2)

    for row in range(2):
        page.locator(_ROWS).nth(row).locator(_CHECKBOX).check()
    page.locator("#run-list-bar-comparison").get_by_role("button", name="Compare", exact=True).click()
    page.get_by_role("menuitem", name="Diff side by side").click()

    grid = page.locator(f"#{COMPARE_GRID_ID}")
    expect(grid.get_by_role("columnheader", name="baseline / fluffy")).to_be_visible()
    expect(grid.get_by_role("columnheader", name="sweep / fluffy")).to_be_visible()
    expect(grid.get_by_role("gridcell", name="loss")).to_be_visible()  # their latest losses differ
    expect(page).to_have_url(re.compile(r"compare=\d+%2C\d+"))

    page.goto(page.url)
    expect(page.get_by_role("dialog", name="Compare runs")).to_be_visible()
    expect(grid.get_by_role("columnheader", name="sweep / fluffy")).to_be_visible()
    assert console_errors == []
