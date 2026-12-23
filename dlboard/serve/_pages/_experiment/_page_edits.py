"""
An edit to an experiment page, and the one way to make it: apply, save, and re-render the panel area.

Or, for a change to only the data the charts draw (a run drawn or hidden, new points logged), redraw in place just the
charts whose data changed (`ChartsOnScreen`).

Every feature's edit callback works out a `PageEdit` -- what it does to the panels, the settings it writes, and
what has to be on screen afterwards -- and hands it to `commit` (or `save_edit`, for an edit the browser has
already drawn itself). The edit is always applied to the page as stored, found by the one the browser holds,
never to the browser's copy of it: a copy can be stale, and writing it back would undo whatever happened since.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Annotated, Any

from dash import NoUpdate, State, no_update
from structlog.stdlib import get_logger

from dlboard.serve import get_data_store
from dlboard.serve._pages._dash_helpers import CallbackStates
from dlboard.serve._pages._experiment import _chart_view as chart_view
from dlboard.serve._pages._experiment import _ids as ids
from dlboard.serve._pages._experiment import _panel_data as panel_data
from dlboard.serve._pages._experiment._focus import focus_banner
from dlboard.serve._pages._experiment._page_model import BasicExperimentPage
from dlboard.serve._pages._experiment._page_repository import load_page, ref_of, save_page
from dlboard.serve._pages._experiment._paging import Paging, reveal
from dlboard.serve._pages._experiment._panel_data import drawn_paging
from dlboard.serve._pages._experiment._panel_view import accordion_view, resolved_paging
from dlboard.serve._pages._experiment._shown_runs import page_scope, runs_in

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

    from dash import html
    from dash.development.base_component import Component

    from dlboard import models
    from dlboard.models import DataStore
    from dlboard.serve._pages._experiment._page_model import DocumentSettings

_log = get_logger(__name__)

type PanelsEdit = Callable[[list[models.PanelInstance[Any, Any]]], list[models.PanelInstance[Any, Any]]]


@dataclass(frozen=True)
class RevealPanel:
    """Show the page of panels the panel named `name` is on."""

    name: str


@dataclass(frozen=True)
class RevealChart:
    """Show the panel holding the chart `chart_id` (a `ChartInstance.id`), on the page of its charts it is on."""

    chart_id: str


@dataclass(frozen=True)
class RevealChartAt:
    """`RevealChart` for whichever chart was at `index` in the panel `panel` *before* the edit moved it."""

    panel: str
    index: int


type Reveal = RevealPanel | RevealChart | RevealChartAt


@dataclass(frozen=True)
class PageEdit:
    """
    One edit to a page -- to its panels, its settings, or both -- and how it should be shown afterwards.

    `tab` and `open_panels` are not saved: they change only the `Paging` the panel area is re-rendered
    with (and so the URL), like `reveal`.
    """

    panels: PanelsEdit | None = None
    document: DocumentSettings | None = None
    tab: str | None = None
    open_panels: Sequence[str] | None = None
    reveal: Reveal | None = None


def _apply(page_json: str, edit: PageEdit) -> tuple[BasicExperimentPage, BasicExperimentPage]:
    """
    The stored page `page_json` names, and that page with `edit` applied and saved (branching if it isn't yours).

    An edit that changes nothing saves nothing, so it never branches a view of your own out of a page that isn't yours.
    One whose chart or panel is gone from the stored page (`NotOnThePageError`) raises before anything is saved.
    """
    store = get_data_store()
    held = BasicExperimentPage.model_validate_json(page_json)
    before = load_page(store, ref_of(held))
    edited = (
        before if edit.panels is None else before.model_copy(update={"panels": edit.panels(before.panels)})
    )
    if edit.document is not None:
        edited = edited.with_settings(edit.document)
    return before, before if edited == before else save_page(store, edited)


def save_edit(page_json: str, edit: PageEdit) -> BasicExperimentPage:
    """Apply and save `edit` without re-rendering -- for an edit the browser has already drawn (`panel_grid_columns.js`)."""
    return _apply(page_json, edit)[1]


def _revealed(
    before: BasicExperimentPage, saved: BasicExperimentPage, paging: Paging, target: Reveal
) -> Paging:
    match target:
        case RevealPanel(name=name):
            return reveal(saved.panels, paging, panel_name=name)
        case RevealChartAt(panel=panel_name, index=index):
            panel = next((p for p in before.panels if p.name == panel_name), None)
            if panel is None or not 0 <= index < len(panel.charts):
                return paging
            return _revealed(before, saved, paging, RevealChart(panel.charts[index].id))
        case RevealChart(chart_id=chart_id):
            holder = next((p.name for p in saved.panels if any(c.id == chart_id for c in p.charts)), None)
            return (
                paging
                if holder is None
                else reveal(saved.panels, paging, panel_name=holder, chart_id=chart_id)
            )


def render_panel_area(
    store: DataStore[...], page: BasicExperimentPage, paging: Paging, *, focus_chart: str | None = None
) -> html.Div:
    """The panel area of `page`: the tabs and panels `paging` shows, a loader in each chart's place (`_chart_lanes.py`)."""
    page = page.drawn()
    paging = resolved_paging(page, drawn_paging(store, page, paging), focus_chart=focus_chart)
    return accordion_view(page, paging, focus_banner(store, page, paging))


def commit(page_json: str, paging_json: str, edit: PageEdit) -> tuple[BasicExperimentPage, html.Div]:
    """Apply and save `edit`, then re-render the whole panel area from the saved page, with `edit.reveal` on screen."""
    before, saved = _apply(page_json, edit)
    paging = Paging.model_validate_json(paging_json).viewing(tab=edit.tab, open_panels=edit.open_panels)
    if edit.reveal is not None:
        paging = _revealed(before, saved, paging, edit.reveal)
    return saved, render_panel_area(get_data_store(), saved, paging)


def refresh(page_json: str, paging_json: str) -> tuple[BasicExperimentPage, html.Div]:
    """
    Re-render the whole panel area from the page as stored, saving nothing.

    For a change to what the page draws that is not an edit of the page: a comparison gaining or losing a run changes
    the data of every chart, but not the page, so it must not fork a copy of it for someone who is not its owner.
    """
    store = get_data_store()
    stored = load_page(store, ref_of(BasicExperimentPage.model_validate_json(page_json)))
    return stored, render_panel_area(store, stored, Paging.model_validate_json(paging_json))


class EditCtx(CallbackStates):
    """The `State`s every page edit reads: the page and paging the browser holds. Each edit's own adds what it needs."""

    page_json: Annotated[str, State(ids.STATE_PAGE_STORAGE, "data")]
    paging_json: Annotated[str, State(ids.PANEL_PAGING_ID, "data")]


def fetch_open_panel_dataframes(
    store: DataStore[...],
    page: BasicExperimentPage,
    chart_ids: Sequence[chart_view.ChartID],
    paging: Paging,
    shown: Mapping[tuple[str, int | None], panel_data.DrawnFrom],
) -> tuple[dict[str, panel_data.PanelData], bool]:
    """
    Fetch the dataframe of each panel with charts on screen, for just those charts -- once per panel.

    Not once per chart: "Auto-generate charts" routinely groups several charts sharing a
    panel, so fetching per panel (rather than per chart) keeps a redraw's cost proportional to how many
    panels are open. And not for the panel's other charts: only one page of them is on screen (see
    `Paging`), so a redraw costs what that page does, however many charts the panel holds. Of the runs the page draws
    (`page_scope`): an experiment's shown runs, or a comparison's but the ones the viewer hid.

    Nor for a chart that still has the stamp it was drawn with (`shown`): its data has not changed, which its
    stamp tells without reading it. A panel of such charts alone is not in what is returned.
    """
    scope = page_scope(store, page, paging.hidden, paging.focus)
    names = panel_data.experiment_names(store, scope)
    panels_by_name = {p.name: p for p in page.panels}
    on_screen = {
        (at.panel, at.index): panel.charts[at.index]
        for at in chart_ids
        if (panel := panels_by_name.get(at.panel)) is not None
        and at.index is not None
        and at.index < len(panel.charts)
    }
    reads = panel_data.ExperimentReads(store)  # its metric names and run names, read once for every panel
    ok = True
    try:
        stamps = panel_data.chart_stamps(store, scope, on_screen.values(), names, reads)
    except Exception:  # noqa: BLE001 -- with no stamps every chart is read, and the badge says something failed
        _log.exception("Failed to stamp the charts on screen for a redraw")
        stamps, ok = dict[str, str](), False
    stale: dict[str, list[models.ChartInstance[Any, Any]]] = {}
    for (panel_name, index), chart in on_screen.items():
        drawn_from = shown.get((panel_name, index))
        if drawn_from is None or not drawn_from.is_current(stamps.get(chart.id, panel_data.NO_STAMP)):
            stale.setdefault(panel_name, []).append(chart)
    dataframes: dict[str, panel_data.PanelData] = {}
    for panel_name, charts in stale.items():
        panel = panels_by_name[panel_name].model_copy(update={"charts": charts})
        try:
            data = panel_data.scope_panel_data(store, scope, panel, names, reads)
        except Exception:  # noqa: BLE001 -- one bad panel must not break the whole redraw
            _log.exception("Failed to fetch panel %r for a redraw", panel_name)
            ok = False
        else:
            dataframes[panel_name] = replace(data, stamps=stamps, runs=runs_in(scope))
    return dataframes, ok


type ChartBodies = list[list[Component] | NoUpdate]
"""
A value for the `children` of each chart body on screen (`CHART_BODY.all()`): `no_update` for one left as it
is.
"""


@dataclass(frozen=True, slots=True)
class Redrawn:
    """What a redraw in place changes of the charts on screen."""

    bodies: ChartBodies
    """What `CHART_BODY.all()`'s `children` become: `no_update` for each chart whose data has not changed."""
    stamps: Mapping[tuple[str, int | None], str]
    """
    The stamp now of each chart that was read again and found to show the same data (a batch sent twice, say).

    Its body is left alone, so its stamp has to be moved on by itself, or every poll after would read it
    again.
    """
    ok: bool
    """Whether everything was read and drawn."""


def refresh_chart_bodies(
    chart_ids: Sequence[chart_view.ChartID],
    panels_by_name: dict[str, models.PanelInstance[Any, Any]],
    dataframes: dict[str, panel_data.PanelData],
    shown: Mapping[tuple[str, int | None], panel_data.DrawnFrom],
    page_size: int,
) -> Redrawn:
    """
    The new body of each chart whose data is no longer what its on-screen body was drawn from.

    `shown` is what each chart's body says it was drawn from (`chart_body`); one that still has the stamp or
    the fingerprint of the data as it is now is left alone (`no_update`).
    """
    contents: ChartBodies = []
    stamps: dict[tuple[str, int | None], str] = {}
    ok = True
    for chart_id in chart_ids:
        panel_name, index = chart_id.panel, chart_id.index
        panel = panels_by_name.get(panel_name)
        data = dataframes.get(panel_name)
        drawn_from = shown.get((panel_name, index))
        if panel is None or data is None or index is None or index >= len(panel.charts):
            contents.append(no_update)
            continue
        chart = panel.charts[index]
        stamp = data.stamp(chart)
        if drawn_from is not None and drawn_from.is_current(stamp):
            contents.append(no_update)
            continue
        try:
            fingerprint = panel_data.chart_data_fingerprint(data.for_chart(chart))
            if drawn_from is not None and fingerprint == drawn_from.fingerprint:
                contents.append(no_update)
                stamps[panel_name, index] = stamp
            else:
                contents.append(chart_view.chart_body(panel, index, data, page_size))
        except Exception:  # noqa: BLE001 -- one bad chart must not break the whole redraw
            _log.exception("Failed to redraw chart %r", f"{panel_name}:{index}")
            contents.append(no_update)
            ok = False
    return Redrawn(contents, stamps, ok)


class ChartsOnScreen(CallbackStates):
    """
    The charts drawn on screen and the data each was drawn from: what is needed to redraw them in place.

    For a change to the data the charts draw that leaves the page's panels as they are -- new points, or a run drawn or
    hidden. The panel area stays mounted, so nothing flashes and no spinner covers it (`commit` and `refresh` draw it
    again whole), and only the charts whose own data changed are drawn again. A callback that redraws in place lists
    these `State`s and `Output(chart_view.CHART_BODY.all(), "children")`.

    A chart still waiting to come into view (`waiting_body`) has no fingerprint, and is not read.
    """

    chart_ids: Annotated[list[chart_view.ChartID], State(chart_view.CHART_BODY.all(), "id")]
    fingerprint_ids: Annotated[list[chart_view.ChartID], State(chart_view.CHART_FINGERPRINT.all(), "id")]
    fingerprints: Annotated[list[str], State(chart_view.CHART_FINGERPRINT.all(), "children")]
    stamp_ids: Annotated[list[chart_view.ChartID], State(chart_view.CHART_STAMP.all(), "id")]
    stamps: Annotated[list[str], State(chart_view.CHART_STAMP.all(), "children")]

    def unchanged(self) -> ChartBodies:
        """The value of `CHART_BODY.all()`'s `children` that leaves every chart as it is."""
        return [no_update] * len(self.chart_ids)

    def restamped(self, stamps: Mapping[tuple[str, int | None], str]) -> list[str | NoUpdate]:
        """The value of `CHART_STAMP.all()`'s `children` that moves on the `stamps` given, and leaves the rest."""
        return [stamps.get((i.panel, i.index), no_update) for i in self.stamp_ids]

    def redraw(
        self, store: DataStore[...], page: BasicExperimentPage, paging: Paging, *, runs_changed: bool = False
    ) -> Redrawn:
        """
        A new body for each chart on screen whose data, as `page` and `paging` draw it, changed.

        With `runs_changed` (which runs the page draws), a chart still waiting waits anew: one being read by
        now is read of the runs as they were, and its answer finds its place gone.
        """
        page = page.drawn()
        stamps = {(i.panel, i.index): s for i, s in zip(self.stamp_ids, self.stamps, strict=True)}
        shown = {
            (i.panel, i.index): panel_data.DrawnFrom(
                fingerprint, stamps.get((i.panel, i.index), panel_data.NO_STAMP)
            )
            for i, fingerprint in zip(self.fingerprint_ids, self.fingerprints, strict=True)
        }
        drawn = [i for i in self.chart_ids if (i.panel, i.index) in shown]
        dataframes, fetched = fetch_open_panel_dataframes(store, page, drawn, paging, shown)
        redrawn = refresh_chart_bodies(
            drawn, {p.name: p for p in page.panels}, dataframes, shown, paging.sizes.charts
        )

        def bodies() -> Iterator[list[Component] | NoUpdate]:
            """What each chart on screen becomes: one that was drawn is the next of those redrawn."""
            read = iter(redrawn.bodies)
            for chart_id in self.chart_ids:
                if (chart_id.panel, chart_id.index) in shown:
                    yield next(read)
                elif runs_changed:
                    yield [chart_view.waiting_body(chart_id)]
                else:
                    yield no_update

        return replace(redrawn, bodies=list(bodies()), ok=fetched and redrawn.ok)
