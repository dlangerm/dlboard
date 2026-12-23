"""
The requests a page draws its charts by, a few at a time: its lanes.

A page arrives with a loader in each chart's place (`_chart_view.waiting_body`), and `charts_in_view.js` asks for each as it
comes into view. It asks by a lane, which carries one chart at a time, so a page never has more than `CHART_LANES` charts
being read however many are in view and however fast it is scrolled: the rest wait in the browser, where one that is
scrolled away again costs nothing. What a server is asked for at once is that many times the pages open on it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, Final, cast

from dash import Input, Output, State, html, no_update
from dash.exceptions import PreventUpdate

from dlboard.serve import get_data_store
from dlboard.serve._component_ids import PatternId
from dlboard.serve._pages._experiment import _page_edits as edits
from dlboard.serve._pages._experiment._chart_view import CHART_WAITING, WaitingID
from dlboard.serve._pages._experiment._ids import ExperimentPage
from dlboard.serve._pages._experiment._page_model import BasicExperimentPage
from dlboard.serve._pages._experiment._page_repository import load_page, ref_of
from dlboard.serve._pages._experiment._paging import Paging

if TYPE_CHECKING:
    from dash import Dash
    from dash.development.base_component import Component

    from dlboard import models
    from dlboard.models import DataStore

CHART_LANES: Final = 2
"""How many charts a page has read and drawn at once."""


class _LanePattern(PatternId[ExperimentPage]):
    """The page's lanes, one per number."""

    KEYS: ClassVar[tuple[str, ...]] = ("lane",)

    def of(self, lane: int) -> dict[str, str | int]:
        return {"type": self.type, "lane": lane}


CHART_LANE: Final = _LanePattern("chart-lane")
"""A lane. Its `data-ask` is the id of the place it was asked to fill, and `data-busy` says whether its request is still out."""


def chart_lanes() -> list[Component]:
    """The page's lanes, which show nothing: in the page itself, so each stays while the charts it carries are drawn anew."""
    return [
        cast("Any", html.Div)(
            id=CHART_LANE.of(lane),
            className="dl-chart-lane",
            hidden=True,
            **{"data-ask": "", "data-busy": ""},
        )
        for lane in range(CHART_LANES)
    ]


def draw_chart(
    store: DataStore[...], page: BasicExperimentPage, paging: Paging, at: WaitingID
) -> list[Component]:
    """
    The body of the chart whose loader is `at`, read on its own: it costs what that chart does, whatever else the page holds.

    Raises `PreventUpdate` for one that cannot be read, or that the page no longer has: its place then says that it did
    not load, and offers to try again.
    """
    page = page.drawn()
    dataframes, _ = edits.fetch_open_panel_dataframes(store, page, [at], paging, {})
    panels: dict[str, models.PanelInstance[Any, Any]] = {p.name: p for p in page.panels}
    [body] = edits.refresh_chart_bodies([at], panels, dataframes, {}, paging.sizes.charts).bodies
    if body is no_update:
        raise PreventUpdate
    return body


def register_chart_lanes(app: Dash) -> None:
    """A callback for each lane, which answers with one chart."""

    def fill(asked_for: str, place_ids: list[dict[str, Any]], states: dict[str, Any]) -> list[Any]:
        """Draw the chart a lane was asked for in its place, which is gone if the page has changed since."""
        at = WaitingID.model_validate_json(asked_for)
        shown = edits.EditCtx.model_validate(states)
        store = get_data_store()
        page = load_page(store, ref_of(BasicExperimentPage.model_validate_json(shown.page_json)))
        body = draw_chart(store, page, Paging.model_validate_json(shown.paging_json), at)
        return [body if WaitingID.model_validate(place) == at else no_update for place in place_ids]

    for lane in range(CHART_LANES):
        # Not `set_props`: Dash never starts the callbacks of what that puts on the page, a chart's own among them.
        app.callback(
            Output(CHART_WAITING.all(), "children", allow_duplicate=True),
            Input(CHART_LANE.of(lane), "data-ask"),
            State(CHART_WAITING.all(), "id"),
            edits.EditCtx.states(),
            prevent_initial_call=True,
            running=[(Output(CHART_LANE.of(lane), "data-busy"), "true", "")],
        )(fill)
