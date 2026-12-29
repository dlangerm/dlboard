"""Tests for which edit controls `accordion_view` offers for a page's current state."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest

from dlboard.conftest import find_props as _find_props
from dlboard.models._view import PanelInstance
from dlboard.plugins.charts.line_chart import LineChart
from dlboard.serve._pages._experiment import _page_model as page_model
from dlboard.serve._pages._experiment import _page_repository as repo
from dlboard.serve._pages._experiment import _panel_view as panel_view
from dlboard.serve._pages._experiment._paging import Paging

if TYPE_CHECKING:
    from dlboard.models import ExperimentId
    from dlboard.plugins.data_stores.sqlite import SQLLiteStore

LineChart.register(allow_override=True)


# ---- toolbar: auto-generate charts (empty view) vs suggest charts (non-empty view) ----


@pytest.mark.parametrize(
    ("panels", "label"),
    [([], "Auto-generate charts"), ([PanelInstance[Any, Any](name="p")], "Suggest charts")],
    ids=["an-empty-view", "a-view-with-panels"],
)
def test_the_button_that_suggests_charts_offers_to_generate_them_all_on_an_empty_view(
    store: SQLLiteStore, experiment_id: ExperimentId, panels: list[PanelInstance[Any, Any]], label: str
) -> None:
    page = store.get_or_create_page(page_model.BasicExperimentPage, experiment_id=experiment_id)
    store.update_page(page.model_copy(update={"panels": panels}))

    loaded = repo.load_page(store, repo.ExperimentRef(experiment_id, None))
    container = panel_view.accordion_view({}, loaded, Paging())

    button = _find_props(cast("list[Any]", container.children), panel_view.SUGGEST_CHARTS_BUTTON_ID)
    assert button is not None
    assert button["children"] == label


def test_accordion_view_delete_panel_reachable_without_opening_a_panel(
    store: SQLLiteStore, experiment_id: ExperimentId
) -> None:
    """The whole point: delete/rename/reorder must be usable without opening (fetching) the panel: its actions menu is."""
    page = store.get_or_create_page(page_model.BasicExperimentPage, experiment_id=experiment_id)
    store.update_page(page.model_copy(update={"panels": [PanelInstance[Any, Any](name="p")]}))

    loaded = repo.load_page(store, repo.ExperimentRef(experiment_id, None))
    container = panel_view.accordion_view({}, loaded, Paging())

    actions = _find_props(
        # pyrefly: ignore [unknown-argument-type]
        cast("Any", container).children,
        panel_view.PANEL_ACTIONS_BUTTON.of("p"),
    )
    assert actions is not None
    assert actions.get("disabled") is not True
