"""
Suggest charts for what an experiment logged and its page does not chart yet: everything, for an empty view.

Owns the suggest-charts drawer (rendered once by the experiment page, beside the panel area: see
`suggest_charts_drawer`), its ids and its callbacks. The buttons that open it ("Suggest charts", a panel's own
"Suggest charts", an empty view's "Auto-generate charts") are part of the panel area's render tree.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Final, NamedTuple, cast, get_args

import dash_mantine_components as dmc
from dash import Dash, Input, NoUpdate, Output, State, ctx, html, no_update
from dash.dcc import Store
from dash.exceptions import PreventUpdate
from pydantic import TypeAdapter

from dlboard.models import ColumnKind, PanelInstance
from dlboard.serve import ClientsideScript, Icon, get_data_store, icon
from dlboard.serve._component_ids import ButtonId, DivId, ModalId, PatternId, StoreId, ValueId
from dlboard.serve._pages import _dash_helpers
from dlboard.serve._pages._experiment import _chart_autogen
from dlboard.serve._pages._experiment import _ids as ids
from dlboard.serve._pages._experiment import _page_edits as edits
from dlboard.serve._pages._experiment import _page_model as page_model
from dlboard.serve._pages._experiment import _panel_data as panel_data
from dlboard.serve._pages._experiment import _panel_view as panel_view
from dlboard.serve._pages._experiment._column_catalog import ColumnCatalog, single_value_metrics
from dlboard.serve._pages._experiment._panel_actions import PANEL_COMMAND, PanelCommand, PanelCommandRequest
from dlboard.serve._pages._experiment._shown_runs import page_experiments

if TYPE_CHECKING:
    from dash.development.base_component import Component


_SUGGEST_ADD_JS = ClientsideScript(Path(__file__).with_name("suggest_add.js"))

_NO_KEYS_MESSAGE = "No metrics or artifacts logged for this experiment yet"
_FILTERED_OUT_MESSAGE: Final = "Nothing matches that filter or exclude."

# --- suggest-charts drawer ---
SUGGEST_DRAWER_ID: ModalId[ids.ExperimentPage] = ModalId("suggest-charts-drawer")
SUGGEST_DELIMITER_ID: ValueId[ids.ExperimentPage] = ValueId("suggest-charts-delimiter")
SUGGEST_MODE_ID: ValueId[ids.ExperimentPage] = ValueId("suggest-charts-mode")
SUGGEST_CONTENT_ID: DivId[ids.ExperimentPage] = DivId("suggest-charts-content")
SUGGEST_SCOPE_STORE_ID: StoreId[ids.ExperimentPage] = StoreId("suggest-charts-scope")
SUGGEST_FILTER_ID: ValueId[ids.ExperimentPage] = ValueId("suggest-charts-filter")
SUGGEST_EXCLUDE_ID: ValueId[ids.ExperimentPage] = ValueId("suggest-charts-exclude")
SUGGEST_FILTERED_ID: StoreId[ids.ExperimentPage] = StoreId("suggest-charts-filtered")
"""Changes when the filter or exclude did, once typing in them pauses (`FILTER_PAUSE_MS`), so the list follows."""
SUGGEST_PAGE_ID: StoreId[ids.ExperimentPage] = StoreId("suggest-charts-page")
SUGGEST_PREV_ID: ButtonId[ids.ExperimentPage] = ButtonId("suggest-charts-prev")
SUGGEST_NEXT_ID: ButtonId[ids.ExperimentPage] = ButtonId("suggest-charts-next")
SUGGEST_SORT_ID: ValueId[ids.ExperimentPage] = ValueId("suggest-charts-sort")
SUGGEST_SELECTION_ID: ValueId[ids.ExperimentPage] = ValueId("suggest-charts-selection")
SUGGEST_CLEAR_ID: ButtonId[ids.ExperimentPage] = ButtonId("suggest-charts-clear")
SUGGEST_ADD_ID: ButtonId[ids.ExperimentPage] = ButtonId("suggest-charts-add")
"""Adds the ticked suggestions, or with none ticked every one the filter leaves (`_to_add`), as it says (`suggest_add.js`)."""
SUGGEST_MATCHING_ID: StoreId[ids.ExperimentPage] = StoreId("suggest-charts-matching")
"""How many suggestions the filter leaves. In the list, so it is of the list on show."""

_SPLIT_MODES: Final = get_args(_chart_autogen.SplitMode)
_SPLIT_MODE_DATA: Final = [{"label": mode.title(), "value": mode} for mode in _SPLIT_MODES]
_SPLIT_MODE: Final = TypeAdapter(_chart_autogen.SplitMode)
"""Checks a mode the browser sent is one the control offers, instead of quietly falling back to the first."""
_DEFAULT_DELIMITER: Final = "/"
FILTER_PAUSE_MS: Final = 300
"""How long after the last key in a filter or exclude box what it filters is listed again: each listing is a fetch."""
_SUGGESTIONS_PER_PAGE: Final = 25
"""How many suggestions the drawer lists on a page: the browser mounts one page of rows, and Previous/Next turn the rest."""


class _SuggestionPattern(PatternId[ids.ExperimentPage]):
    """A family of components with one per suggested chart, by the kind and key of what it would show."""

    KEYS: ClassVar[tuple[str, ...]] = ("kind", "key")

    def of(self, kind: ColumnKind, key: str) -> dict[str, str]:
        return {"type": self.type, "kind": kind.value, "key": key}


_ADD_SUGGESTION: Final = _SuggestionPattern("add-suggestion")


class _SuggestionID(_dash_helpers.TriggeredId):
    kind: ColumnKind
    key: str


def suggest_charts_drawer() -> dmc.Drawer:
    """The drawer, for the experiment page to render once, beside the panel area."""
    return dmc.Drawer(
        id=SUGGEST_DRAWER_ID,
        title="Suggested charts",
        position="right",
        size="md",
        opened=False,
        children=[
            Store(id=SUGGEST_SCOPE_STORE_ID, data=None),
            Store(id=SUGGEST_PAGE_ID, data=1),
            Store(id=SUGGEST_FILTERED_ID),
            dmc.Text(
                "Each metric and artifact name is split on the delimiter, and grouped into a panel by its first part "
                "(prefix) or last part (suffix).",
                size="sm",
                c="dimmed",
                mb="xs",
            ),
            dmc.Group(
                [
                    dmc.TextInput(
                        id=SUGGEST_DELIMITER_ID, label="Delimiter", value=_DEFAULT_DELIMITER, w=90, size="sm"
                    ),
                    dmc.SegmentedControl(
                        id=SUGGEST_MODE_ID, data=_SPLIT_MODE_DATA, value=_SPLIT_MODES[0], size="sm"
                    ),
                ],
                gap="sm",
                mb="sm",
                align="flex-end",
            ),
            # Sticky, so the button that adds stays in reach however far down a long list you have scrolled.
            dmc.Stack(
                [
                    dmc.TextInput(id=SUGGEST_FILTER_ID, placeholder="Filter by name or panel", size="sm"),
                    dmc.TextInput(id=SUGGEST_EXCLUDE_ID, placeholder="Exclude, e.g. grad, val/*", size="sm"),
                    dmc.Group(
                        [
                            dmc.SegmentedControl(
                                id=SUGGEST_SORT_ID,
                                data=[
                                    {"value": sort.value, "label": f"By {sort.value}"}
                                    for sort in _chart_autogen.SuggestSort
                                ],
                                value=_chart_autogen.SuggestSort.NAME.value,
                                size="xs",
                            ),
                            dmc.Button(
                                "Clear", id=SUGGEST_CLEAR_ID, variant="default", size="xs", n_clicks=0
                            ),
                            dmc.Button(
                                "Add all",
                                id=SUGGEST_ADD_ID,
                                size="xs",
                                disabled=True,
                                n_clicks=0,
                            ),
                        ],
                        gap="xs",
                    ),
                ],
                gap="xs",
                pb="sm",
                style={
                    "position": "sticky",
                    "top": 0,
                    "zIndex": 1,
                    "background": "var(--mantine-color-body)",
                },
            ),
            dmc.CheckboxGroup(id=SUGGEST_SELECTION_ID, value=[], children=html.Div(id=SUGGEST_CONTENT_ID)),
        ],
    )


class _Page(NamedTuple):
    """One page of a list of `total` suggestions: page `number` of `pages`, its `items` starting at the `first` (from 1)."""

    items: list[_chart_autogen.Suggestion]
    number: int
    pages: int
    total: int
    first: int

    @classmethod
    def of(cls, suggestions: list[_chart_autogen.Suggestion], number: int | None) -> _Page:
        """Page `number` of `suggestions`, `_SUGGESTIONS_PER_PAGE` to a page, clamped to the pages there are."""
        pages = max(1, math.ceil(len(suggestions) / _SUGGESTIONS_PER_PAGE))
        number = min(max(number or 1, 1), pages)
        start = (number - 1) * _SUGGESTIONS_PER_PAGE
        return cls(
            suggestions[start : start + _SUGGESTIONS_PER_PAGE], number, pages, len(suggestions), start + 1
        )


def _pager(page: _Page) -> list[Component]:
    """Previous/Next and which page is showing, under a list of more than one page."""
    if page.pages <= 1:
        return []
    last = page.first + len(page.items) - 1
    return [
        dmc.Group(
            [
                dmc.Button(
                    "Previous",
                    id=SUGGEST_PREV_ID,
                    variant="default",
                    size="xs",
                    n_clicks=0,
                    disabled=page.number <= 1,
                ),
                dmc.Text(
                    f"Page {page.number} of {page.pages}: {page.first}-{last} of {page.total}",
                    c="dimmed",
                    size="sm",
                ),
                dmc.Button(
                    "Next",
                    id=SUGGEST_NEXT_ID,
                    variant="default",
                    size="xs",
                    n_clicks=0,
                    disabled=page.number >= page.pages,
                ),
            ],
            justify="space-between",
            mt="sm",
        )
    ]


def _section_title(kind: _chart_autogen.SuggestionKind) -> str:
    """The heading over the drawer's suggestions of `kind`."""
    match kind:
        case ColumnKind.METRIC:
            return "Metrics"
        case ColumnKind.FAMILY:
            return "Metric families"
        case ColumnKind.CLAIMED:
            return "Plugin charts"
        case ColumnKind.ARTIFACT:
            return "Artifacts"
        case ColumnKind.HISTOGRAM:
            return "Histograms"
        case ColumnKind.RUN_CONTEXT:
            return "Run context"


def _render_suggestions(page: _Page, *, filtered_out_all: bool = False) -> Component:
    """
    The suggestion rows, each a checkbox (for the selection) plus a one-click add, and Previous/Next to turn the page.

    `filtered_out_all` says the list is empty because of the filter or exclude, not because there is nothing left to chart.
    """

    def _row(s: _chart_autogen.Suggestion) -> Component:
        return dmc.Group(
            [
                dmc.Checkbox(
                    value=s.selection_value,
                    size="sm",
                    label=dmc.Stack(
                        [
                            dmc.Text(s.key, size="sm", ff="monospace"),
                            dmc.Text([icon(Icon.MOVE_TO), " ", s.panel_name], size="xs", c="dimmed"),
                        ],
                        gap=0,
                    ),
                ),
                dmc.ActionIcon(
                    icon(Icon.ADD),
                    id=_ADD_SUGGESTION.of(s.kind, s.key),
                    n_clicks=0,
                    variant="light",
                    size="sm",
                    **cast("dict[str, Any]", {"aria-label": f"Add a chart for {s.key}"}),
                ),
            ],
            justify="space-between",
            wrap="nowrap",
        )

    # One pass, straight into the sections it will be rendered in.
    sections: dict[_chart_autogen.SuggestionKind, list[Component]] = {
        kind: [] for kind in get_args(_chart_autogen.SuggestionKind)
    }
    for s in page.items:
        sections[s.kind].append(_row(s))
    nothing_left = _FILTERED_OUT_MESSAGE if filtered_out_all else "Everything logged already has a chart."
    return dmc.Stack(
        [
            Store(id=SUGGEST_MATCHING_ID, data=page.total),
            *([] if page.items else [dmc.Text(nothing_left, c="dimmed", size="sm")]),
            *(
                part
                for kind, rows in sections.items()
                if rows
                for part in (dmc.Text(_section_title(kind), fw=600, size="sm", mt="sm"), *rows)
            ),
            *_pager(page),
        ],
        gap="xs",
    )


class _Listing(_dash_helpers.CallbackStates):
    """How the drawer groups and narrows its suggestions: the delimiter and mode of the grouping, and the panel in scope."""

    delimiter: Annotated[str | None, State(SUGGEST_DELIMITER_ID, "value")]
    mode: Annotated[str | None, State(SUGGEST_MODE_ID, "value")]
    scope: Annotated[str | None, State(SUGGEST_SCOPE_STORE_ID, "data")]


class _View(_dash_helpers.CallbackStates):
    """What the drawer's list shows of its suggestions: the filter, the exclude patterns, the sort, and the page."""

    filter_text: Annotated[str | None, State(SUGGEST_FILTER_ID, "value")]
    exclude: Annotated[str | None, State(SUGGEST_EXCLUDE_ID, "value")]
    sort: Annotated[str | None, State(SUGGEST_SORT_ID, "value")]
    page: Annotated[int | None, State(SUGGEST_PAGE_ID, "data")]


class _Drawer(_Listing, _View):
    """The drawer as it is: its listing and what is ticked, and the page of the panels it is of."""

    selected: Annotated[list[str] | None, State(SUGGEST_SELECTION_ID, "value")]
    page_json: Annotated[str, State(ids.STATE_PAGE_STORAGE, "data")]


class _DrawerEdit(_Drawer):
    """The drawer, and the paging of the panels a chart it adds goes into."""

    paging_json: Annotated[str, State(ids.PANEL_PAGING_ID, "data")]


def _listed(
    page_json: str, listing: _Listing, catalog: ColumnCatalog | None = None
) -> tuple[ColumnCatalog, list[_chart_autogen.Suggestion]]:
    """
    Every suggestion the page leaves uncharted, those for the panel `scope` names if there is one (`_chart_autogen.suggestions_for_panel`), with the catalog they came from.

    `catalog` is the one already loaded for this request, if there is one: adding a chart changes the page, not the keys.

    Built for each request rather than kept in the browser, which would otherwise hold a list that grows with every
    metric. What charts one gets is only worked out as it is added (`_add_charts`).
    """
    curr_page = page_model.BasicExperimentPage.model_validate_json(page_json)
    store = get_data_store()
    experiments = page_experiments(store, curr_page)
    if catalog is None:
        catalog = ColumnCatalog.of_page(store, curr_page)
    lightning = panel_data.any_lightning(store, experiments)

    def suggest(keys: _chart_autogen.LoggedKeys) -> list[_chart_autogen.Suggestion]:
        return _chart_autogen.build_suggestions(
            keys,
            catalog,
            delimiter=listing.delimiter or _DEFAULT_DELIMITER,
            mode=_SPLIT_MODE.validate_python(listing.mode),
            lightning=lightning,
        )

    suggestions = suggest(_chart_autogen.find_uncharted_keys(curr_page.panels, catalog))
    if listing.scope is None:
        return catalog, suggestions
    panel = next((p for p in curr_page.panels if p.name == listing.scope), PanelInstance(name=listing.scope))
    return catalog, _chart_autogen.suggestions_for_panel(
        suggestions, panel, suggest(_chart_autogen.find_charted_keys([panel], catalog))
    )


def _matching(suggestions: list[_chart_autogen.Suggestion], view: _View) -> list[_chart_autogen.Suggestion]:
    return _chart_autogen.matching(suggestions, text=view.filter_text or "", exclude=view.exclude or "")


def _page(suggestions: list[_chart_autogen.Suggestion], view: _View) -> _Page:
    """The page of the suggestions the view leaves that it asks for, clamped to the pages there are."""
    sort = _chart_autogen.SuggestSort(view.sort or _chart_autogen.SuggestSort.NAME)
    return _Page.of(_chart_autogen.in_order(_matching(suggestions, view), sort), view.page)


def _listing(suggestions: list[_chart_autogen.Suggestion], view: _View) -> Component:
    """The drawer's list: one page of the suggestions the filter, exclude and sort leave."""
    page = _page(suggestions, view)
    return _render_suggestions(page, filtered_out_all=bool(suggestions) and not page.items)


def _resolve_suggestion_trigger(
    n_clicks: int, panel_request: dict[str, Any] | None, current_scope: str | None
) -> tuple[str | None, bool | NoUpdate]:
    """
    The suggestion scope (`None` = whole experiment) and whether to open the drawer.

    A panel's "Suggest charts" (`panel_actions.js`) scopes it to the panel. Raises `PreventUpdate` for a freshly-mounted
    button's own spurious "triggered" report (see
    `refresh_suggestions`); otherwise falls back to `current_scope`/leaving `opened` alone for any
    other trigger (the drawer's own delimiter/mode inputs, which only need suggestions recomputed).
    """
    triggered_id = cast(
        "str | dict[str, str] | None",
        ctx.triggered_id,
    )
    if not triggered_id:
        raise PreventUpdate
    if triggered_id == panel_view.SUGGEST_CHARTS_BUTTON_ID:
        if not n_clicks:
            raise PreventUpdate
        return None, True
    if triggered_id == PANEL_COMMAND.of(PanelCommand.SUGGEST):  # a panel's own "Suggest charts"
        return PanelCommandRequest.model_validate(panel_request).panel, True
    return current_scope, no_update


class _SuggestCtx(_View):
    """What opening or regrouping the drawer lists from: the grouping, which fires it too, and the drawer as it was."""

    delimiter: Annotated[str | None, Input(SUGGEST_DELIMITER_ID, "value")]
    mode: Annotated[str | None, Input(SUGGEST_MODE_ID, "value")]
    page_json: Annotated[str, State(ids.STATE_PAGE_STORAGE, "data")]
    current_scope: Annotated[str | None, State(SUGGEST_SCOPE_STORE_ID, "data")]


def _add_charts(page_json: str, paging_json: str, chosen: list[_chart_autogen.Suggestion]) -> tuple[Any, str]:
    """
    Add the charts of every suggestion in `chosen` to their panels, in one page update.

    Returns the re-rendered page content and the saved page. However many are chosen, the page is saved and rebuilt
    once -- adding them one click at a time did that per chart.
    """
    if not chosen:  # pressed before the list could say that nothing matches, and disable the button
        raise PreventUpdate
    store = get_data_store()
    held = page_model.BasicExperimentPage.model_validate_json(page_json)
    experiments = page_experiments(store, held)

    def with_chosen(panels: list[PanelInstance[Any, Any]]) -> list[PanelInstance[Any, Any]]:
        return _chart_autogen.panels_with(
            panels, chosen, single_value=lambda metrics: single_value_metrics(store, experiments, metrics)
        )

    edit = edits.PageEdit(panels=with_chosen)
    if not held.panels:
        panels = with_chosen([])
        edit = edits.PageEdit(
            panels=lambda stored: with_chosen(stored) if stored else panels,
            # An experiment of artifacts alone has nothing on the default tab: it opens on its first panel's.
            tab=panels[0].tab,
            open_panels=_chart_autogen.panel_to_open(panels),
        )
    page, container = edits.commit(page_json, paging_json, edit)
    return container, page.model_dump_json()


class _OpenedDrawer(NamedTuple):
    """The suggestions drawer as `refresh_suggestions` lists it: each field is an output of it, in its order."""

    opened: bool | NoUpdate
    title: str | NoUpdate
    content: Component
    scope: str | None
    selected: list[str]
    filter_text: str | NoUpdate
    exclude: str | NoUpdate
    page: int


def _register_suggestions(app: Dash) -> None:
    @app.callback(
        Output(SUGGEST_DRAWER_ID, "opened", allow_duplicate=True),
        Output(SUGGEST_DRAWER_ID, "title", allow_duplicate=True),
        Output(SUGGEST_CONTENT_ID, "children", allow_duplicate=True),
        Output(SUGGEST_SCOPE_STORE_ID, "data", allow_duplicate=True),
        Output(SUGGEST_SELECTION_ID, "value", allow_duplicate=True),
        Output(SUGGEST_FILTER_ID, "value", allow_duplicate=True),
        Output(SUGGEST_EXCLUDE_ID, "value", allow_duplicate=True),
        Output(SUGGEST_PAGE_ID, "data", allow_duplicate=True),
        Input(panel_view.SUGGEST_CHARTS_BUTTON_ID, "n_clicks", allow_optional=True),
        Input(PANEL_COMMAND.of(PanelCommand.SUGGEST), "data"),
        _SuggestCtx.states(),
        prevent_initial_call=True,
    )
    def refresh_suggestions(
        n_clicks: int, panel_request: dict[str, Any] | None, states: dict[str, Any]
    ) -> _OpenedDrawer:
        suggest_ctx = _SuggestCtx.model_validate(states)
        # The page's Suggest button mounting for the first time reports itself as "triggered" with `n_clicks` still 0:
        # it is rendered into a container of its own (the panel controls row), separate from the delimiter/mode inputs
        # below, so `ctx.triggered_id` resolves to the button on that mount even though nothing was clicked.
        scope, opened = _resolve_suggestion_trigger(n_clicks, panel_request, suggest_ctx.current_scope)
        # The drawer outlives each opening, filter and exclude boxes included: a fresh opening starts unfiltered,
        # while regrouping (delimiter/mode) keeps whatever is typed. Either way it is a new list, from its first page.
        fresh = opened is True
        filter_value, exclude_value = ("", "") if fresh else (no_update, no_update)
        view = suggest_ctx.model_copy(
            update={"page": 1, **({"filter_text": "", "exclude": ""} if fresh else {})}
        )

        title = f"Suggested charts for {scope}" if scope else "Suggested charts"
        catalog, suggestions = _listed(
            suggest_ctx.page_json,
            _Listing(delimiter=suggest_ctx.delimiter, mode=suggest_ctx.mode, scope=scope),
        )
        content: Component = (
            _listing(suggestions, view)
            if catalog.has_chartable_keys
            else dmc.Text(_NO_KEYS_MESSAGE, c="dimmed", size="sm")
        )
        # A different scope, or a regrouping, is a different list: whatever was ticked no longer applies.
        return _OpenedDrawer(
            opened=opened,
            title=title,
            content=content,
            scope=scope,
            selected=[],
            filter_text=filter_value,
            exclude=exclude_value,
            page=1,
        )

    @app.callback(
        Output(SUGGEST_CONTENT_ID, "children", allow_duplicate=True),
        Output(SUGGEST_PAGE_ID, "data", allow_duplicate=True),
        Input(SUGGEST_FILTERED_ID, "data"),
        Input(SUGGEST_SORT_ID, "value"),
        _Drawer.states(),
        prevent_initial_call=True,
    )
    def filter_and_sort_suggestions(
        _filtered: int | None, _sort: str | None, states: dict[str, Any]
    ) -> tuple[Component, int]:
        """Re-list the uncharted keys the filter and exclude leave, from their first page: the ticked boxes survive."""
        drawer = _Drawer.model_validate(states).model_copy(update={"page": 1})
        _catalog, suggestions = _listed(drawer.page_json, drawer)
        return _listing(suggestions, drawer), 1

    @app.callback(
        Output(SUGGEST_CONTENT_ID, "children", allow_duplicate=True),
        Output(SUGGEST_PAGE_ID, "data", allow_duplicate=True),
        Input(SUGGEST_PREV_ID, "n_clicks"),
        Input(SUGGEST_NEXT_ID, "n_clicks"),
        _Drawer.states(),
        prevent_initial_call=True,
    )
    def turn_suggestion_page(
        prev_clicks: int | None, next_clicks: int | None, states: dict[str, Any]
    ) -> tuple[Component, int]:
        """Show the page before or after the one listed, of what the drawer lists now."""
        # The buttons mount with no clicks each time the list is drawn, which is nothing to turn.
        if not (prev_clicks or next_clicks):
            raise PreventUpdate
        drawer = _Drawer.model_validate(states)
        _catalog, suggestions = _listed(drawer.page_json, drawer)
        step = 1 if cast("str | None", ctx.triggered_id) == SUGGEST_NEXT_ID else -1
        turned = drawer.model_copy(update={"page": (drawer.page or 1) + step})
        number = _page(suggestions, turned).number
        return _listing(suggestions, turned.model_copy(update={"page": number})), number

    @app.callback(
        Output(SUGGEST_SELECTION_ID, "value", allow_duplicate=True),
        Input(SUGGEST_CLEAR_ID, "n_clicks"),
        prevent_initial_call=True,
    )
    def untick_suggestions(n_clicks: int | None) -> list[str]:
        if not n_clicks:
            raise PreventUpdate
        return []

    app.clientside_callback(
        _SUGGEST_ADD_JS.bind(_chart_autogen.AUTO_MAX_CHARTS),
        Output(SUGGEST_ADD_ID, "children"),
        Output(SUGGEST_ADD_ID, "disabled"),
        Input(SUGGEST_SELECTION_ID, "value"),
        Input(SUGGEST_MATCHING_ID, "data", allow_optional=True),  # there once the drawer has listed something
    )
    app.clientside_callback(
        _dash_helpers.ONCE_TYPING_PAUSES_JS.bind(FILTER_PAUSE_MS),
        Output(SUGGEST_FILTERED_ID, "data"),
        Input(SUGGEST_FILTER_ID, "value"),
        Input(SUGGEST_EXCLUDE_ID, "value"),
        prevent_initial_call=True,
    )


class _AddedCharts(NamedTuple):
    """What adding suggested charts writes, in the order of the callback's outputs."""

    container: Component
    page_json: str
    content: Component
    selected: list[str]
    opened: bool


def _to_add(drawer: _Drawer, suggestions: list[_chart_autogen.Suggestion]) -> list[_chart_autogen.Suggestion]:
    """What the drawer's button adds of `suggestions`: the ticked ones, or with none ticked all the filter leaves."""
    if drawer.selected:
        ticked = set(drawer.selected)
        return [s for s in suggestions if s.selection_value in ticked]
    return _chart_autogen.within_limit(_matching(suggestions, drawer))


def _register_suggestion_adds(app: Dash) -> None:
    @app.callback(
        Output(ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(SUGGEST_CONTENT_ID, "children", allow_duplicate=True),
        Output(SUGGEST_SELECTION_ID, "value", allow_duplicate=True),
        Output(SUGGEST_DRAWER_ID, "opened", allow_duplicate=True),
        Input(SUGGEST_ADD_ID, "n_clicks"),
        Input(_ADD_SUGGESTION.all(), "n_clicks"),
        _DrawerEdit.states(),
        prevent_initial_call=True,
    )
    def add_suggested_charts(
        add_clicks: int | None, _row_clicks: list[int], states: dict[str, Any]
    ) -> _AddedCharts:
        """Add what the drawer's button does (`_to_add`), or the one suggestion whose own + was pressed, and close the drawer."""
        drawer = _DrawerEdit.model_validate(states)
        selected: list[str] = []
        if cast("str | dict[str, str] | None", ctx.triggered_id) == SUGGEST_ADD_ID:
            if not add_clicks:
                raise PreventUpdate
            catalog, suggestions = _listed(drawer.page_json, drawer)
            chosen = _to_add(drawer, suggestions)
        else:
            clicked = _dash_helpers.require_triggered_id(_SuggestionID)
            catalog, suggestions = _listed(drawer.page_json, drawer)
            chosen = [s for s in suggestions if (s.kind, s.key) == (clicked.kind, clicked.key)]
            selected = [v for v in drawer.selected or [] if v not in {s.selection_value for s in chosen}]
        container, page_json = _add_charts(drawer.page_json, drawer.paging_json, chosen)
        _catalog, left = _listed(page_json, drawer, catalog)
        return _AddedCharts(
            container=container,
            page_json=page_json,
            content=_listing(left, drawer),
            selected=selected,
            opened=False,
        )


def register_chart_suggestions_callbacks(app: Dash) -> None:
    _register_suggestions(app)
    _register_suggestion_adds(app)
