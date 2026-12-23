"""
The requests a page draws its charts by, a few at a time: its lanes.

A page arrives with a loader in each chart's place (`_chart_view.waiting_body`), and `charts_in_view.js` asks
for the charts as they come into view: by a lane, which carries the charts of one panel that are in view, all
of them in one request. A panel is what is read at once (`fetch_panel_data`): what several of its charts draw
is asked of the database once, and none of its charts by a read of its own. A page never has more than
`panels_loaded_at_once` panels being read however many are in view and however fast it is
scrolled: the rest wait in the browser, where one that is scrolled away again costs nothing. What a server is
asked for at once is that many times the pages open on it.

A chart drawn once is kept in the browser, and put back when its place is on the page again (a tab gone back
to) rather than read and drawn anew. The charts put back are then checked against the store by one request for
all of them, which reads only those whose data has changed since.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Final

from dash import Input, NoUpdate, Output, State, html, no_update
from dash.dcc import Store
from pydantic import PositiveInt, TypeAdapter
from pydantic_settings import BaseSettings, SettingsConfigDict

from dlboard.serve import ClientsideScript, get_data_store
from dlboard.serve._component_ids import PatternId, StoreId
from dlboard.serve._pages._dash_helpers import attributes
from dlboard.serve._pages._experiment import _page_edits as edits
from dlboard.serve._pages._experiment._chart_view import CHART_BODY, CHART_STAMP, CHART_WAITING, WaitingID
from dlboard.serve._pages._experiment._ids import ExperimentPage
from dlboard.serve._pages._experiment._page_model import BasicExperimentPage
from dlboard.serve._pages._experiment._page_repository import load_page, ref_of
from dlboard.serve._pages._experiment._paging import Paging

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from dash import Dash
    from dash.development.base_component import Component

    from dlboard import models
    from dlboard.models import DataStore


class ChartLoadSettings(BaseSettings):
    """`DLBOARD_*` environment variables bounding how much a page asks for at once as its charts come into view."""

    model_config = SettingsConfigDict(env_prefix="DLBOARD_")

    panels_loaded_at_once: PositiveInt = 2
    """
    How many panels a page has read, and their charts in view drawn, at once: how many lanes it has. Raise it to fill a
    tall page sooner where the server and its database have room, lower it where many people view heavy charts.
    """


class _LanePattern(PatternId[ExperimentPage]):
    """The page's lanes, one per number."""

    KEYS: ClassVar[tuple[str, ...]] = ("lane",)

    def of(self, lane: int) -> dict[str, str | int]:
        return {"type": self.type, "lane": lane}


CHART_LANE: Final = _LanePattern("chart-lane")
"""
A lane. Its `data-ask` is the ids of the places it was asked to fill, and `data-busy` says whether its request
is still out.
"""


CHARTS_PUT_BACK_ID: StoreId[ExperimentPage] = StoreId("charts-put-back")
"""
Written by `charts_in_view.js` when it has charts to put back, and holds how often it has:
`charts_put_back.js` does.
"""
CHARTS_RECHECK_ID: StoreId[ExperimentPage] = StoreId("charts-recheck")
"""
Written by `charts_in_view.js` once it has put charts back, for `recheck` to see whether their data has
changed.
"""

_PUT_BACK_JS = ClientsideScript(Path(__file__).with_name("charts_put_back.js"))


def chart_lanes() -> list[Component]:
    """
    The page's lanes, which show nothing, and the stores it asks for the charts it kept by.

    In the page itself, so each stays while the charts it carries are drawn anew.
    """
    return [
        Store(id=CHARTS_PUT_BACK_ID),
        Store(id=CHARTS_RECHECK_ID),
        *(
            html.Div(
                id=CHART_LANE.of(lane),
                className="dl-chart-lane",
                hidden=True,
                **attributes({"data-ask": "", "data-busy": ""}),
            )
            for lane in range(ChartLoadSettings().panels_loaded_at_once)
        ),
    ]


class _KeptCharts(edits.ChartsOnScreen, edits.EditCtx):
    """The charts on screen, some of which the browser had kept, and the page they are of."""


_PLACES: Final = TypeAdapter(list[WaitingID])
"""What `charts_in_view.js` asks a lane for."""


def draw_charts(
    store: DataStore[...], page: BasicExperimentPage, paging: Paging, places: Sequence[WaitingID]
) -> Mapping[WaitingID, list[Component] | NoUpdate]:
    """
    The body of each chart whose loader is in `places`, read together, a read for each panel: it costs what those draw.

    `no_update` for one that cannot be read, or that the page no longer has: its place then says that it did
    not load, and offers to try again.
    """
    page = page.drawn()
    dataframes, _ = edits.fetch_open_panel_dataframes(store, page, places, paging, {})
    panels: dict[str, models.PanelInstance[Any, Any]] = {p.name: p for p in page.panels}
    drawn = edits.refresh_chart_bodies(places, panels, dataframes, {}, paging.sizes.charts)
    return dict(zip(places, drawn.bodies, strict=True))


def register_chart_lanes(app: Dash) -> None:
    """A callback for each lane, answering with a panel's charts in view, and those that put back what the browser kept."""

    def fill(asked_for: str, place_ids: list[dict[str, Any]], states: dict[str, Any]) -> edits.ChartBodies:
        """Draw the charts a lane was asked for in their places, which are gone if the page has changed since."""
        places = _PLACES.validate_json(asked_for)
        shown = edits.EditCtx.model_validate(states)
        store = get_data_store()
        page = load_page(store, ref_of(BasicExperimentPage.model_validate_json(shown.page_json)))
        drawn = draw_charts(store, page, Paging.model_validate_json(shown.paging_json), places)
        return [drawn.get(WaitingID.model_validate(place), no_update) for place in place_ids]

    for lane in range(ChartLoadSettings().panels_loaded_at_once):
        # Not `set_props`: Dash never starts the callbacks of what that puts on the page, a chart's own among
        # them.
        app.callback(
            Output(CHART_WAITING.all(), "children", allow_duplicate=True),
            Input(CHART_LANE.of(lane), "data-ask"),
            State(CHART_WAITING.all(), "id"),
            edits.EditCtx.states(),
            prevent_initial_call=True,
            running=[(Output(CHART_LANE.of(lane), "data-busy"), "true", "")],
        )(fill)

    app.clientside_callback(
        _PUT_BACK_JS.source,
        Output(CHART_WAITING.all(), "children", allow_duplicate=True),
        Input(CHARTS_PUT_BACK_ID, "data"),
        State(CHART_WAITING.all(), "id"),
        prevent_initial_call=True,
    )

    @app.callback(
        Output(CHART_BODY.all(), "children", allow_duplicate=True),
        Output(CHART_STAMP.all(), "children", allow_duplicate=True),
        Input(CHARTS_RECHECK_ID, "data"),
        _KeptCharts.states(),
        prevent_initial_call=True,
    )
    def recheck(_asked: int, states: dict[str, Any]) -> tuple[edits.ChartBodies, list[str | NoUpdate]]:
        """Draw again each chart on screen whose data is not what it was when the browser kept it, as a live update would."""
        shown = _KeptCharts.model_validate(states)
        store = get_data_store()
        page = load_page(store, ref_of(BasicExperimentPage.model_validate_json(shown.page_json)))
        redrawn = shown.redraw(store, page, Paging.model_validate_json(shown.paging_json))
        return redrawn.bodies, shown.restamped(redrawn.stamps)
