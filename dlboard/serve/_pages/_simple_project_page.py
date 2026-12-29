"""A project page: its experiments, comparisons, sharing and plugins' tabs, plus an inline "new experiment" field."""

from __future__ import annotations

import typing
from typing import TYPE_CHECKING, NamedTuple

import dash_mantine_components as dmc
from dash import Dash, Input, NoUpdate, Output, State, no_update
from dash.exceptions import PreventUpdate

from dlboard.models import ActivityStats, NewExperiment, ProjectId, ProjectRole, Scope, has_scope
from dlboard.serve import Icon, get_current_user, get_data_store, get_project_role, icon
from dlboard.serve import _constants as constants
from dlboard.serve._component_ids import ButtonId, DivId, ModalId, ValueId
from dlboard.serve._pages import _card_grid
from dlboard.serve._pages._comparison._cards import COMPARISON_CARDS
from dlboard.serve._pages._comparison._new import new_comparison_form
from dlboard.serve._pages._dash_helpers import entity_card, register_tab_url
from dlboard.serve._pages._dataframe_helpers import experiment_display_name
from dlboard.serve._pages._delete_confirm import (
    DeleteConfirmIds,
    register_delete_callbacks,
    render_delete_control,
)
from dlboard.serve._pages._merge_into import MergeIds, register_merge_callbacks, render_merge_control
from dlboard.serve._pages._onboarding import first_experiment_snippet, onboarding_card
from dlboard.serve._pages._page_header import PageHeaderIds, page_header, register_page_header
from dlboard.serve._pages._page_sections import ProjectPageTab, project_tabs
from dlboard.serve._pages._pins._pinned_runs import pinned_runs_shells
from dlboard.serve._pages._pins._pinned_runs import register as register_pinned_runs
from dlboard.serve._pages._project_members import register_members_callbacks, render_members_section
from dlboard.serve._url import relative_path

if TYPE_CHECKING:
    from collections.abc import Mapping

    from dash.development.base_component import Component

    from dlboard.models import DataStore, Experiment, Project


class _ProjectPage:
    """Page tag: marks a component id as belonging to `simple_project_page.py`."""


NEW_EXP_BUTTON_ID: ButtonId[_ProjectPage] = ButtonId("new-experiment-button")
NEW_EXP_NAME_ID: ValueId[_ProjectPage] = ValueId("new-experiment-name")
PROJECT_TABS_ID: typing.Final = ValueId[_ProjectPage]("project-tabs")

PROJECT_HEADER_IDS = PageHeaderIds[_ProjectPage].of("project")

PROJECT_DELETE_IDS = DeleteConfirmIds(
    button=ButtonId[_ProjectPage]("delete-project-button"),
    modal=ModalId[_ProjectPage]("delete-project-modal"),
    confirm=ButtonId[_ProjectPage]("delete-project-confirm"),
    cancel=ButtonId[_ProjectPage]("delete-project-cancel"),
)

PROJECT_MERGE_IDS = MergeIds(
    button=ButtonId[_ProjectPage]("merge-project-button"),
    modal=ModalId[_ProjectPage]("merge-project-modal"),
    target=ValueId[_ProjectPage]("merge-project-target"),
    error=DivId[_ProjectPage]("merge-project-error"),
    confirm=ButtonId[_ProjectPage]("merge-project-confirm"),
    cancel=ButtonId[_ProjectPage]("merge-project-cancel"),
)


def _experiment_card(experiment: Experiment, stats: ActivityStats) -> Component:
    return entity_card(
        title=experiment_display_name(experiment),
        description=experiment.description,
        href=relative_path(f"/experiment/{experiment.id}"),
        stats=stats,
        class_name="experiment-card",
    )


def _read_experiments(
    store: DataStore[...], project_id: ProjectId, name_contains: str, offset: int
) -> _card_grid.Cards:
    found = store.search_experiments(
        project_id, name_contains=name_contains, limit=_card_grid.PAGE_SIZE, offset=offset
    )
    stats = store.get_experiment_stats(project_id, experiment_ids=[e.id for e in found.experiments])
    return _card_grid.Cards(
        found.total, [_experiment_card(e, stats.get(e.id, ActivityStats())) for e in found.experiments]
    )


def _no_experiments(project_id: ProjectId, query: _card_grid.CardQuery) -> Component:
    """None matches the filter; or there are none yet, so how to log the first."""
    if query.q:
        return dmc.Text("No experiment matches.", c="dimmed", size="sm")
    return onboarding_card(
        title="No experiments yet — log your first run", snippet=first_experiment_snippet(project_id)
    )


EXPERIMENT_CARDS = _card_grid.CardSource(
    grid=_card_grid.CardGrid.EXPERIMENTS, label="Experiments", read=_read_experiments, empty=_no_experiments
)
"""The project page's experiments, the newest first."""


_MERGE_BODY: typing.Final = (
    "Every experiment of this project moves into the one you pick, and one named as one of its own is merged into it. "
    "This project's members keep their role there. Then this project is gone: a merge can't be undone."
)


def _merge_targets(store: DataStore[...], project_id: ProjectId) -> list[dict[str, str]]:
    """The projects this one can be merged into: the other ones the viewer owns, as `merge_projects` asks."""
    admin = has_scope(get_current_user(), Scope.ALL)
    return [
        {"value": str(p.id), "label": f"{p.name} (#{p.id})"}
        for p in store.get_projects()
        if p.id != project_id and (admin or get_project_role(p.id) is ProjectRole.OWNER)
    ]


def _visible_project(project_id: ProjectId) -> Project:
    project = get_data_store().get_project(project_id)
    if project is None:
        msg = f"Project {project_id} doesn't exist, or you don't have access to it"
        raise LookupError(msg)
    return project


def render_project_page(project_id: ProjectId, query: Mapping[str, str]) -> list[Component]:
    """
    The whole project page, rendered in the page's own `layout()` -- no callback round trip -- as its URL's `query` asks.

    With the sidebar's stores of pinned runs only when the project is there to show: they draw it on their own, and
    drawing a project the viewer can't see is refused (#772).
    """
    store = get_data_store()
    project = store.get_project(project_id)
    if project is None:
        return [
            dmc.Container(
                dmc.Text("This project doesn't exist, or you don't have access to it.", c="dimmed"), py="xl"
            )
        ]
    members = render_members_section(project)
    tabs = [
        (
            ProjectPageTab.EXPERIMENTS,
            "Experiments",
            _card_grid.card_grid(
                EXPERIMENT_CARDS,
                store,
                project_id,
                _card_grid.CardQuery.of(_card_grid.CardGrid.EXPERIMENTS, query),
            ),
        ),
        (
            ProjectPageTab.COMPARISONS,
            "Comparisons",
            [
                new_comparison_form(),
                _card_grid.card_grid(
                    COMPARISON_CARDS,
                    store,
                    project_id,
                    _card_grid.CardQuery.of(_card_grid.CardGrid.COMPARISONS, query),
                ),
            ],
        ),
        *([(ProjectPageTab.SHARING, "Sharing", members)] if members is not None else []),
        *((tab.key, tab.label, drawn) for tab, drawn in project_tabs(project)),
    ]
    keys = [str(key) for key, _label, _drawn in tabs]
    asked = query.get("tab", "")
    page = dmc.Container(
        [
            dmc.Box(
                page_header(
                    PROJECT_HEADER_IDS,
                    title=project.name,
                    description=project.description,
                    actions=[
                        *render_merge_control(
                            PROJECT_MERGE_IDS,
                            entity_noun="project",
                            targets=_merge_targets(store, project_id),
                            body=_MERGE_BODY,
                        ),
                        *render_delete_control(
                            PROJECT_DELETE_IDS, label="Delete project", entity_noun="project", icon_only=True
                        ),
                    ],
                    aside=[
                        dmc.Group(
                            [
                                dmc.TextInput(
                                    id=NEW_EXP_NAME_ID,
                                    placeholder="New experiment name",
                                    w=240,
                                    **typing.cast(
                                        "dict[str, typing.Any]", {"aria-label": "New experiment name"}
                                    ),
                                ),
                                dmc.Button("Create", id=NEW_EXP_BUTTON_ID, leftSection=icon(Icon.ADD)),
                            ],
                            gap="xs",
                            align="flex-start",
                            wrap="nowrap",
                        )
                    ],
                ),
                mb="lg",
            ),
            # A tab each, so what plugins add never lengthens the page, and says whose it is (#615). Every tab is drawn
            # here, in the page's own layout: switching tabs costs nothing, and a callback writing into one finds it.
            dmc.Tabs(
                [
                    dmc.TabsList([dmc.TabsTab(label, value=str(key)) for key, label, _drawn in tabs]),
                    *(dmc.TabsPanel(drawn, value=str(key), pt="md") for key, _label, drawn in tabs),
                ],
                id=PROJECT_TABS_ID,
                value=asked if asked in keys else str(ProjectPageTab.EXPERIMENTS),
            ),
        ],
        size="lg",
        py="xl",
    )
    return [page, *pinned_runs_shells(project_id)]


class _Created(NamedTuple):
    """What `create_experiment` writes, in the order of its outputs: whatever it leaves out stays as it was."""

    cards: Component | NoUpdate | None = no_update
    count: Component | NoUpdate = no_update
    pages: int | NoUpdate = no_update
    page: int | NoUpdate = no_update
    pager_style: dict[str, str] | NoUpdate = no_update
    filter_style: dict[str, str] | NoUpdate = no_update
    filter_text: str | NoUpdate = no_update
    name: str | NoUpdate = no_update
    error: str | None = None
    tab: str | NoUpdate = no_update


def register(app: Dash) -> None:
    """Wire the project page's create/edit/delete actions, and the sidebar of pinned runs."""
    _card_grid.register_card_grid(app, EXPERIMENT_CARDS)
    _card_grid.register_card_grid(app, COMPARISON_CARDS)
    experiments = _card_grid.CardGrid.EXPERIMENTS

    @app.callback(
        Output(experiments.list_id, "children", allow_duplicate=True),
        Output(experiments.count_id, "children", allow_duplicate=True),
        Output(experiments.pager_id, "total", allow_duplicate=True),
        Output(experiments.pager_id, "value", allow_duplicate=True),
        Output(experiments.pager_id, "style", allow_duplicate=True),
        Output(experiments.filter_id, "style", allow_duplicate=True),
        Output(experiments.filter_id, "value"),
        Output(NEW_EXP_NAME_ID, "value"),
        Output(NEW_EXP_NAME_ID, "error"),
        Output(PROJECT_TABS_ID, "value"),
        Input(NEW_EXP_BUTTON_ID, "n_clicks"),
        Input(NEW_EXP_NAME_ID, "n_submit"),
        State(constants.STATE_PROJECT_ID, "data"),
        State(NEW_EXP_NAME_ID, "value"),
        prevent_initial_call=True,
    )
    def create_experiment(
        n_clicks: int | None, n_submit: int | None, project_id: ProjectId, name: str | None
    ) -> _Created:
        if not n_clicks and not n_submit:
            raise PreventUpdate
        if not name or not name.strip():
            return _Created(error="Give the experiment a name")
        store = get_data_store()
        store.create_experiment(
            NewExperiment(project_id=project_id, name=name.strip(), created_by=get_current_user().id)
        )
        # The new experiment is the newest: the first page, unfiltered, shows it, on the Experiments tab.
        cards = _card_grid.redraw_cards(EXPERIMENT_CARDS, store, project_id, _card_grid.CardQuery())
        return _Created(*cards, filter_text="", name="", tab=str(ProjectPageTab.EXPERIMENTS))

    def _fetch_project_header(project_id: ProjectId) -> tuple[str, str]:
        project = _visible_project(project_id)
        return project.name, project.description

    def _save_project_description(
        project_id: ProjectId, _name: str | None, description: str
    ) -> tuple[str, str]:
        project = _visible_project(project_id)
        updated = get_data_store().update_project(project.model_copy(update={"description": description}))
        return updated.name, updated.description

    register_page_header(
        app,
        PROJECT_HEADER_IDS,
        State(constants.STATE_PROJECT_ID, "data"),
        fetch=_fetch_project_header,
        save=_save_project_description,
    )

    def _delete_project(project_id: ProjectId) -> str:
        store = get_data_store()
        store.delete_project(project_id, get_current_user())
        return relative_path("/")

    register_delete_callbacks(
        app,
        PROJECT_DELETE_IDS,
        State(constants.STATE_PROJECT_ID, "data"),
        on_confirm=_delete_project,
    )

    def _merge_project(project_id: ProjectId, target_id: int) -> str:
        get_data_store().merge_projects(project_id, ProjectId(target_id), get_current_user())
        return relative_path(f"/project/{target_id}")

    register_merge_callbacks(
        app, PROJECT_MERGE_IDS, State(constants.STATE_PROJECT_ID, "data"), on_confirm=_merge_project
    )
    register_members_callbacks(app)
    register_pinned_runs(app)
    register_tab_url(app, PROJECT_TABS_ID)
