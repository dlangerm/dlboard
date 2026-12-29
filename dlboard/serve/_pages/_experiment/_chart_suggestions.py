"""
Auto-populate charts for a brand-new (empty) view; suggest charts for un-charted keys otherwise.

Owns the suggest-charts drawer and the auto-generate modal (both rendered once by the experiment page,
beside the panel area -- see `chart_suggestion_shells`), their ids, and the callbacks that drive both
flows. The buttons that open them ("Suggest charts", a panel's own "Suggest charts", an empty view's
"Auto-generate charts") are part of the panel area's render tree.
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
from dlboard.serve._pages._dash_helpers import (
    ONCE_TYPING_PAUSES_JS,
    CallbackStates,
    TriggeredId,
    require_triggered_id,
)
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


_SUGGEST_SELECTION_JS = ClientsideScript(Path(__file__).with_name("suggest_selection.js"))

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
SUGGEST_SELECT_ALL_ID: ButtonId[ids.ExperimentPage] = ButtonId("suggest-charts-select-all")
SUGGEST_CLEAR_ID: ButtonId[ids.ExperimentPage] = ButtonId("suggest-charts-clear")
SUGGEST_ADD_SELECTED_ID: ButtonId[ids.ExperimentPage] = ButtonId("suggest-charts-add-selected")

# --- auto-generate modal, opened from an empty view's `AUTO_POPULATE_OPEN_ID` ---
AUTO_POPULATE_MODAL_ID: ModalId[ids.ExperimentPage] = ModalId("auto-populate-modal")
AUTO_POPULATE_DELIMITER_ID: ValueId[ids.ExperimentPage] = ValueId("auto-populate-delimiter")
AUTO_POPULATE_MODE_ID: ValueId[ids.ExperimentPage] = ValueId("auto-populate-mode")
AUTO_POPULATE_FILTER_ID: ValueId[ids.ExperimentPage] = ValueId("auto-populate-filter")
AUTO_POPULATE_EXCLUDE_ID: ValueId[ids.ExperimentPage] = ValueId("auto-populate-exclude")
AUTO_POPULATE_FILTERED_ID: StoreId[ids.ExperimentPage] = StoreId("auto-populate-filtered")
"""As `SUGGEST_FILTERED_ID`, for the preview."""
AUTO_POPULATE_PREVIEW_ID: DivId[ids.ExperimentPage] = DivId("auto-populate-preview")
AUTO_POPULATE_PAGE_ID: StoreId[ids.ExperimentPage] = StoreId("auto-populate-page")
AUTO_POPULATE_PREV_ID: ButtonId[ids.ExperimentPage] = ButtonId("auto-populate-prev")
AUTO_POPULATE_NEXT_ID: ButtonId[ids.ExperimentPage] = ButtonId("auto-populate-next")
AUTO_POPULATE_BUTTON_ID: ButtonId[ids.ExperimentPage] = ButtonId("auto-populate-button")
AUTO_POPULATE_CANCEL_ID: ButtonId[ids.ExperimentPage] = ButtonId("auto-populate-cancel")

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


class _SuggestionID(TriggeredId):
    kind: ColumnKind
    key: str


def _split_mode_control(control_id: ValueId[ids.ExperimentPage]) -> dmc.SegmentedControl:
    return dmc.SegmentedControl(id=control_id, data=_SPLIT_MODE_DATA, value=_SPLIT_MODES[0], size="sm")


def _filter_inputs(
    filter_id: ValueId[ids.ExperimentPage], exclude_id: ValueId[ids.ExperimentPage]
) -> list[Component]:
    """What to look for and what to leave out (`_chart_autogen.KeyFilter`), the same in the suggestions drawer and auto-generate."""
    return [
        dmc.TextInput(id=filter_id, placeholder="Filter by name or panel", size="sm"),
        dmc.TextInput(id=exclude_id, placeholder="Exclude, e.g. grad, val/*", size="sm"),
    ]


def _suggest_charts_drawer() -> dmc.Drawer:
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
            dmc.Group(
                [
                    dmc.TextInput(
                        id=SUGGEST_DELIMITER_ID, label="Delimiter", value=_DEFAULT_DELIMITER, w=90, size="sm"
                    ),
                    _split_mode_control(SUGGEST_MODE_ID),
                ],
                gap="sm",
                mb="sm",
            ),
            # Sticky, so "Add selected" stays in reach however far down a long list you have scrolled.
            dmc.Stack(
                [
                    *_filter_inputs(SUGGEST_FILTER_ID, SUGGEST_EXCLUDE_ID),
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
                                f"Select all (up to {_chart_autogen.AUTO_MAX_CHARTS})",
                                id=SUGGEST_SELECT_ALL_ID,
                                variant="default",
                                size="xs",
                                n_clicks=0,
                            ),
                            dmc.Button(
                                "Clear", id=SUGGEST_CLEAR_ID, variant="default", size="xs", n_clicks=0
                            ),
                            dmc.Button(
                                "Add selected (0)",
                                id=SUGGEST_ADD_SELECTED_ID,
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


def _auto_populate_modal() -> dmc.Modal:
    """The confirm modal behind an empty view's "Auto-generate charts": a preview of the panels it would make."""
    return dmc.Modal(
        id=AUTO_POPULATE_MODAL_ID,
        title="Auto-generate charts",
        size="lg",
        opened=False,
        children=dmc.Stack(
            [
                dmc.Text(
                    "Each metric and artifact name is split on the delimiter, and grouped into a "
                    "panel by its first part (prefix) or last part (suffix).",
                    size="sm",
                    c="dimmed",
                ),
                dmc.Group(
                    [
                        dmc.TextInput(
                            id=AUTO_POPULATE_DELIMITER_ID,
                            label="Delimiter",
                            value=_DEFAULT_DELIMITER,
                            w=90,
                            size="sm",
                        ),
                        dmc.Stack(
                            [
                                dmc.Text("Group by", size="sm", fw=500),
                                _split_mode_control(AUTO_POPULATE_MODE_ID),
                            ],
                            gap=4,
                        ),
                    ],
                    align="flex-end",
                ),
                *_filter_inputs(AUTO_POPULATE_FILTER_ID, AUTO_POPULATE_EXCLUDE_ID),
                Store(id=AUTO_POPULATE_PAGE_ID, data=1),
                Store(id=AUTO_POPULATE_FILTERED_ID),
                html.Div(id=AUTO_POPULATE_PREVIEW_ID),
                dmc.Group(
                    [
                        dmc.Button("Cancel", id=AUTO_POPULATE_CANCEL_ID, variant="default"),
                        dmc.Button("Create charts", id=AUTO_POPULATE_BUTTON_ID, n_clicks=0),
                    ],
                    justify="flex-end",
                ),
            ]
        ),
    )


def chart_suggestion_shells() -> list[Component]:
    """The suggest-charts drawer and auto-generate modal, for the experiment page to render once, beside the panel area."""
    return [_suggest_charts_drawer(), _auto_populate_modal()]


class _AutoPopulateCtx(edits.EditCtx):
    """How auto-generate groups the keys it charts and which it keeps, as "Create charts" reads them."""

    delimiter: Annotated[str | None, State(AUTO_POPULATE_DELIMITER_ID, "value")]
    mode: Annotated[str | None, State(AUTO_POPULATE_MODE_ID, "value")]
    filter_text: Annotated[str | None, State(AUTO_POPULATE_FILTER_ID, "value")]
    exclude: Annotated[str | None, State(AUTO_POPULATE_EXCLUDE_ID, "value")]


class _AutoPreviewCtx(CallbackStates):
    """The same, each of which updates the preview (what is typed, once it pauses), and the modal and page it previews."""

    delimiter: Annotated[str | None, Input(AUTO_POPULATE_DELIMITER_ID, "value")]
    mode: Annotated[str | None, Input(AUTO_POPULATE_MODE_ID, "value")]
    filtered: Annotated[int | None, Input(AUTO_POPULATE_FILTERED_ID, "data")]
    filter_text: Annotated[str | None, State(AUTO_POPULATE_FILTER_ID, "value")]
    exclude: Annotated[str | None, State(AUTO_POPULATE_EXCLUDE_ID, "value")]
    opened: Annotated[bool, State(AUTO_POPULATE_MODAL_ID, "opened")]
    page_json: Annotated[str, State(ids.STATE_PAGE_STORAGE, "data")]


class _Page[T](NamedTuple):
    """One page of a list of `total` items: page `number` of `pages`, its `items` starting at the `first` (from 1)."""

    items: list[T]
    number: int
    pages: int
    total: int
    first: int

    @classmethod
    def of(cls, items: list[T], number: int | None, per_page: int) -> _Page[T]:
        """Page `number` of `items`, `per_page` to a page, clamped to the pages there are."""
        pages = max(1, math.ceil(len(items) / per_page))
        number = min(max(number or 1, 1), pages)
        start = (number - 1) * per_page
        return cls(items[start : start + per_page], number, pages, len(items), start + 1)


def _pager(
    page: _Page[Any], prev_id: ButtonId[ids.ExperimentPage], next_id: ButtonId[ids.ExperimentPage]
) -> list[Component]:
    """Previous/Next and which page is showing, under a list of more than one page: the drawer's and the preview's."""
    if page.pages <= 1:
        return []
    last = page.first + len(page.items) - 1
    return [
        dmc.Group(
            [
                dmc.Button(
                    "Previous",
                    id=prev_id,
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
                    id=next_id,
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


def _render_suggestions(
    page: _Page[_chart_autogen.Suggestion], *, filtered_out_all: bool = False
) -> Component:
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
    if not any(sections.values()):
        return dmc.Text(
            _FILTERED_OUT_MESSAGE if filtered_out_all else "Everything logged already has a chart.",
            c="dimmed",
            size="sm",
        )
    return dmc.Stack(
        [
            part
            for kind, rows in sections.items()
            if rows
            for part in (dmc.Text(_section_title(kind), fw=600, size="sm", mt="sm"), *rows)
        ]
        + _pager(page, SUGGEST_PREV_ID, SUGGEST_NEXT_ID),
        gap="xs",
    )


class _Listing(CallbackStates):
    """How the drawer groups and narrows its suggestions: the delimiter and mode of the grouping, and the panel in scope."""

    delimiter: Annotated[str | None, State(SUGGEST_DELIMITER_ID, "value")]
    mode: Annotated[str | None, State(SUGGEST_MODE_ID, "value")]
    scope: Annotated[str | None, State(SUGGEST_SCOPE_STORE_ID, "data")]


class _View(CallbackStates):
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
    metric. A listed suggestion needs only its key and its panel, so its chart is built without judging each key's
    shape: `_suggestions_to_add` gives the ones actually added their real chart.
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
    return _chart_autogen.visible_suggestions(
        suggestions,
        text=view.filter_text or "",
        exclude=view.exclude or "",
        sort=_chart_autogen.SuggestSort(view.sort or _chart_autogen.SuggestSort.NAME),
    )


def _page(suggestions: list[_chart_autogen.Suggestion], view: _View) -> _Page[_chart_autogen.Suggestion]:
    """The page of the suggestions the view leaves that it asks for, clamped to the pages there are."""
    return _Page.of(_matching(suggestions, view), view.page, _SUGGESTIONS_PER_PAGE)


def _listing(suggestions: list[_chart_autogen.Suggestion], view: _View) -> Component:
    """The drawer's list: one page of the suggestions the filter, exclude and sort leave."""
    return _render_suggestions(
        _page(suggestions, view),
        filtered_out_all=bool(suggestions) and not _matching(suggestions, view),
    )


def _suggestions_to_add(
    page_json: str, listing: _Listing, picked: frozenset[tuple[ColumnKind, str]]
) -> tuple[ColumnCatalog, list[_chart_autogen.Suggestion]]:
    """
    The suggestions `picked` names, with the charts they would be added as, and the catalog they were made from.

    They are those the drawer lists (`_chart_autogen.build_suggestions` of every uncharted key), but a metric's chart depends on its
    shape, so the picked metrics, and one metric of each picked family, are judged.
    """
    curr_page = page_model.BasicExperimentPage.model_validate_json(page_json)
    store = get_data_store()
    experiments = page_experiments(store, curr_page)
    catalog = ColumnCatalog.of_page(store, curr_page)
    uncharted = _chart_autogen.find_uncharted_keys(curr_page.panels, catalog)
    delimiter, split_mode = (
        listing.delimiter or _DEFAULT_DELIMITER,
        _SPLIT_MODE.validate_python(listing.mode),
    )
    families = _chart_autogen.metric_families(catalog.metrics, delimiter)
    judged = [
        key if kind is ColumnKind.METRIC else families[key][0]
        for kind, key in picked
        if kind is ColumnKind.METRIC or (kind is ColumnKind.FAMILY and key in families)
    ]
    suggestions = _chart_autogen.build_suggestions(
        uncharted,
        catalog,
        single_value=single_value_metrics(store, experiments, judged),
        delimiter=delimiter,
        mode=split_mode,
        lightning=panel_data.any_lightning(store, experiments),
    )
    chosen = [s for s in suggestions if (s.kind, s.key) in picked]
    # A panel's own drawer lists suggestions moved into it (`_chart_autogen.suggestions_for_panel`), so they are added there too.
    scope = listing.scope
    return catalog, chosen if scope is None else [s._replace(panel_name=scope) for s in chosen]


def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


_PREVIEW_PANELS_PER_PAGE: Final = 20
"""
How many panels the preview lists on a page. Each is a handful of Mantine components, and the browser spends about
12 ms on each (239 panels -- grouping a Lightning run by suffix -- froze it for 3 s), so it mounts one page of them and
Previous/Next turn the rest, as the suggestions drawer does. The heading counts every panel and chart.
"""


def _auto_groups(
    grouping: _AutoPreviewCtx | _AutoPopulateCtx,
) -> tuple[ColumnCatalog, _chart_autogen.PanelGroups, int]:
    """The catalog of the page `grouping` is of, the panels auto-generate would make of it, and the charts it leaves out."""
    store = get_data_store()
    page = page_model.BasicExperimentPage.model_validate_json(grouping.page_json)
    catalog = ColumnCatalog.of_page(store, page)
    groups, left_out = _chart_autogen.limit_panel_groups(
        _chart_autogen.group_keys_into_panels(
            catalog,
            delimiter=grouping.delimiter or _DEFAULT_DELIMITER,
            mode=_SPLIT_MODE.validate_python(grouping.mode),
            lightning=panel_data.any_lightning(store, page_experiments(store, page)),
            keep=_chart_autogen.KeyFilter.of(grouping.filter_text, grouping.exclude),
            claims=_chart_autogen.claimed_charts(catalog.metrics, list(catalog.artifact_chart_types)),
        )
    )
    return catalog, groups, left_out


def _preview_page(
    groups: _chart_autogen.PanelGroups, number: int | None
) -> _Page[tuple[str, _chart_autogen.PanelKeys]]:
    return _Page.of(list(groups.items()), number, _PREVIEW_PANELS_PER_PAGE)


def _render_auto_preview(
    groups: _chart_autogen.PanelGroups, *, page: int | None = 1, left_out: int = 0
) -> Component:
    """
    What "Create charts" would add: page `page` of its panels (`_PREVIEW_PANELS_PER_PAGE` each), with the keys in each.

    `left_out` counts the charts past the limit, which "Create charts" leaves for "Suggest charts" to add.
    """
    n_charts = sum(len(keys) for _tab, keys in groups.values())
    listed = _preview_page(groups, page)
    return dmc.Stack(
        [
            dmc.Text(f"{_plural(len(groups), 'panel')} · {_plural(n_charts, 'chart')}", size="sm", fw=600),
            dmc.ScrollAreaAutosize(
                dmc.Stack(
                    [
                        dmc.Paper(
                            [
                                dmc.Group(
                                    [
                                        dmc.Text(panel_name, size="sm", fw=600),
                                        dmc.Group(
                                            [
                                                dmc.Text(
                                                    tab or page_model.UNGROUPED_TAB_LABEL,
                                                    size="xs",
                                                    c="dimmed",
                                                ),
                                                dmc.Badge(
                                                    _plural(len(keys), "chart"), variant="light", size="sm"
                                                ),
                                            ],
                                            gap="xs",
                                            wrap="nowrap",
                                        ),
                                    ],
                                    justify="space-between",
                                    wrap="nowrap",
                                ),
                                dmc.Text(
                                    ", ".join(key for key, _kind in keys), size="xs", c="dimmed", lineClamp=2
                                ),
                            ],
                            withBorder=True,
                            radius="sm",
                            px="sm",
                            py="xs",
                        )
                        for panel_name, (tab, keys) in listed.items
                    ],
                    gap="xs",
                ),
                # Autosize: a plain ScrollArea only scrolls at a fixed height, and under a max-height its list never scrolled.
                mah=320,
                type="auto",
            ),
            *_pager(listed, AUTO_POPULATE_PREV_ID, AUTO_POPULATE_NEXT_ID),
        ]
        + (
            [
                dmc.Text(
                    f"{_plural(left_out, 'more chart')} not made here: Suggest charts can add them.",
                    size="xs",
                    c="dimmed",
                )
            ]
            if left_out
            else []
        ),
        gap="xs",
    )


def _register_auto_preview(app: Dash) -> None:
    @app.callback(
        Output(AUTO_POPULATE_MODAL_ID, "opened"),
        Output(AUTO_POPULATE_PREVIEW_ID, "children"),
        Output(AUTO_POPULATE_BUTTON_ID, "disabled"),
        Output(AUTO_POPULATE_PAGE_ID, "data"),
        # Optional: only an empty view offers it, while the modal is always on the page.
        Input(panel_view.AUTO_POPULATE_OPEN_ID, "n_clicks", allow_optional=True),
        _AutoPreviewCtx.states(),
        prevent_initial_call=True,
    )
    def preview_auto_populate(
        n_clicks: int | None, states: dict[str, Any]
    ) -> tuple[bool | NoUpdate, Component, bool, int]:
        """Open the confirm modal, and keep its preview in step with the grouping, filter and exclude picked, from its first page."""
        preview = _AutoPreviewCtx.model_validate(states)
        opening = cast("str | None", ctx.triggered_id) == panel_view.AUTO_POPULATE_OPEN_ID
        if (opening and not n_clicks) or (not opening and not preview.opened):
            raise PreventUpdate
        catalog, groups, left_out = _auto_groups(preview)
        if not catalog.has_chartable_keys:
            return True, dmc.Text(_NO_KEYS_MESSAGE, c="dimmed", size="sm"), True, 1
        opened = True if opening else no_update
        if not groups:
            return opened, dmc.Text(_FILTERED_OUT_MESSAGE, c="dimmed", size="sm"), True, 1
        return opened, _render_auto_preview(groups, left_out=left_out), False, 1

    @app.callback(
        Output(AUTO_POPULATE_PREVIEW_ID, "children", allow_duplicate=True),
        Output(AUTO_POPULATE_PAGE_ID, "data", allow_duplicate=True),
        Input(AUTO_POPULATE_PREV_ID, "n_clicks"),
        Input(AUTO_POPULATE_NEXT_ID, "n_clicks"),
        State(AUTO_POPULATE_PAGE_ID, "data"),
        _AutoPopulateCtx.states(),
        prevent_initial_call=True,
    )
    def turn_preview_page(
        prev_clicks: int | None, next_clicks: int | None, number: int | None, states: dict[str, Any]
    ) -> tuple[Component, int]:
        """Show the page of panels before or after the one listed, of what auto-generate would make now."""
        # The buttons mount with no clicks each time the preview is drawn, which is nothing to turn.
        if not (prev_clicks or next_clicks):
            raise PreventUpdate
        _catalog, groups, left_out = _auto_groups(_AutoPopulateCtx.model_validate(states))
        step = 1 if cast("str | None", ctx.triggered_id) == AUTO_POPULATE_NEXT_ID else -1
        turned = _preview_page(groups, (number or 1) + step).number
        return _render_auto_preview(groups, page=turned, left_out=left_out), turned


def _register_auto_populate(app: Dash) -> None:
    @app.callback(
        Output(AUTO_POPULATE_MODAL_ID, "opened", allow_duplicate=True),
        Input(AUTO_POPULATE_CANCEL_ID, "n_clicks"),
        prevent_initial_call=True,
    )
    def cancel_auto_populate(n_clicks: int | None) -> bool:
        if not n_clicks:
            raise PreventUpdate
        return False

    # The modal is always on the page (`chart_suggestion_shells`), not inside the empty view this
    # replaces, so creating the charts closes it here rather than by unmounting it.
    @app.callback(
        Output(ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(AUTO_POPULATE_MODAL_ID, "opened", allow_duplicate=True),
        Input(AUTO_POPULATE_BUTTON_ID, "n_clicks"),
        _AutoPopulateCtx.states(),
        prevent_initial_call=True,
    )
    def auto_populate_charts(n_clicks: int, states: dict[str, Any]) -> tuple[Any, str, bool]:
        auto_populate_ctx = _AutoPopulateCtx.model_validate(states)
        if not n_clicks:
            raise PreventUpdate
        store = get_data_store()
        shown = page_model.BasicExperimentPage.model_validate_json(auto_populate_ctx.page_json)
        experiments = page_experiments(store, shown)
        catalog = ColumnCatalog.of_page(store, shown)
        if not catalog.has_chartable_keys:
            raise ValueError(_NO_KEYS_MESSAGE)
        split_mode = _SPLIT_MODE.validate_python(auto_populate_ctx.mode)
        lightning = panel_data.any_lightning(store, experiments)

        panels = _chart_autogen.build_auto_panels(
            catalog,
            delimiter=auto_populate_ctx.delimiter or _DEFAULT_DELIMITER,
            mode=split_mode,
            lightning=lightning,
            keep=_chart_autogen.KeyFilter.of(auto_populate_ctx.filter_text, auto_populate_ctx.exclude),
            single_value=lambda keys: single_value_metrics(store, experiments, keys),
        )
        if not panels:  # pressed before the preview could say that nothing matches, and disable the button
            raise PreventUpdate
        page, container = edits.commit(
            auto_populate_ctx.page_json,
            auto_populate_ctx.paging_json,
            edits.PageEdit(
                panels=lambda _panels: panels,
                # An experiment of artifacts alone has nothing on the default tab: it opens on its first panel's.
                tab=panels[0].tab,
                open_panels=_chart_autogen.panel_to_open(panels),
            ),
        )
        return container, page.model_dump_json(), False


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
    Add the chart of every suggestion in `chosen` to its panel, in one page update.

    Returns the re-rendered page content and the saved page. However many are chosen, the page is saved and rebuilt
    once -- adding them one click at a time did that per chart.
    """
    if not chosen:
        raise PreventUpdate

    def add_all(panels: list[Any]) -> list[Any]:
        for s in chosen:
            for chart in s.charts:
                panels = page_model.add_chart_to_panel_by_name(panels, s.panel_name, chart, tab=s.tab)
        return panels

    page, container = edits.commit(page_json, paging_json, edits.PageEdit(panels=add_all))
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
        Input(SUGGEST_SELECT_ALL_ID, "n_clicks"),
        Input(SUGGEST_CLEAR_ID, "n_clicks"),
        _Drawer.states(),
        prevent_initial_call=True,
    )
    def select_suggestions(
        select_all_clicks: int | None, clear_clicks: int | None, states: dict[str, Any]
    ) -> list[str]:
        """
        Tick every suggestion the filter leaves (not only the page shown), keeping what was ticked; or untick all.

        At most `_chart_autogen.AUTO_MAX_CHARTS` are ticked at once, as many as auto-generate makes: adding thousands of charts to a
        page is not something a click should do, and a filter narrows the rest.
        """
        drawer = _Drawer.model_validate(states)
        if cast("str | None", ctx.triggered_id) == SUGGEST_CLEAR_ID:
            if not clear_clicks:
                raise PreventUpdate
            return []
        if not select_all_clicks:
            raise PreventUpdate
        _catalog, suggestions = _listed(drawer.page_json, drawer)
        shown = [s.selection_value for s in _matching(suggestions, drawer)]
        return [*dict.fromkeys([*(drawer.selected or []), *shown])][: _chart_autogen.AUTO_MAX_CHARTS]

    app.clientside_callback(
        _SUGGEST_SELECTION_JS.source,
        Output(SUGGEST_ADD_SELECTED_ID, "children"),
        Output(SUGGEST_ADD_SELECTED_ID, "disabled"),
        Input(SUGGEST_SELECTION_ID, "value"),
    )


class _AddedCharts(NamedTuple):
    """What adding suggested charts writes, in the order of the callbacks' outputs."""

    container: Component
    page_json: str
    content: Component
    selected: list[str]
    opened: bool


def _register_suggestion_adds(app: Dash) -> None:
    @app.callback(
        Output(ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(SUGGEST_CONTENT_ID, "children", allow_duplicate=True),
        Output(SUGGEST_SELECTION_ID, "value", allow_duplicate=True),
        Output(SUGGEST_DRAWER_ID, "opened", allow_duplicate=True),
        Input(_ADD_SUGGESTION.all(), "n_clicks"),
        _DrawerEdit.states(),
        prevent_initial_call=True,
    )
    def add_suggested_chart(_n_clicks_list: list[int], states: dict[str, Any]) -> _AddedCharts:
        drawer = _DrawerEdit.model_validate(states)
        clicked = require_triggered_id(_SuggestionID)
        picked = frozenset({(clicked.kind, clicked.key)})
        catalog, chosen = _suggestions_to_add(drawer.page_json, drawer, picked)
        container, saved_page = _add_charts(drawer.page_json, drawer.paging_json, chosen)
        _catalog, suggestions = _listed(saved_page, drawer, catalog)
        still_ticked = [v for v in drawer.selected or [] if _chart_autogen.parse_selection([v]) != picked]
        # Closes the drawer, so the chart just added is in view.
        return _AddedCharts(
            container=container,
            page_json=saved_page,
            content=_listing(suggestions, drawer),
            selected=still_ticked,
            opened=False,
        )

    @app.callback(
        Output(ids.METRIC_CONTENT_ID, "children", allow_duplicate=True),
        Output(ids.STATE_PAGE_STORAGE, "data", allow_duplicate=True),
        Output(SUGGEST_CONTENT_ID, "children", allow_duplicate=True),
        Output(SUGGEST_SELECTION_ID, "value", allow_duplicate=True),
        Output(SUGGEST_DRAWER_ID, "opened", allow_duplicate=True),
        Input(SUGGEST_ADD_SELECTED_ID, "n_clicks"),
        _DrawerEdit.states(),
        prevent_initial_call=True,
    )
    def add_selected_suggestions(n_clicks: int | None, states: dict[str, Any]) -> _AddedCharts:
        """Add every ticked suggestion's chart at once, wherever the current filter has scrolled them."""
        drawer = _DrawerEdit.model_validate(states)
        if not n_clicks:
            raise PreventUpdate
        picked = _chart_autogen.parse_selection(drawer.selected or [])
        catalog, chosen = _suggestions_to_add(drawer.page_json, drawer, picked)
        container, saved_page = _add_charts(drawer.page_json, drawer.paging_json, chosen)
        _catalog, suggestions = _listed(saved_page, drawer, catalog)
        return _AddedCharts(
            container=container,
            page_json=saved_page,
            content=_listing(suggestions, drawer),
            selected=[],
            opened=False,
        )


def _register_filter_pauses(app: Dash) -> None:
    for filter_id, exclude_id, filtered_id in (
        (SUGGEST_FILTER_ID, SUGGEST_EXCLUDE_ID, SUGGEST_FILTERED_ID),
        (AUTO_POPULATE_FILTER_ID, AUTO_POPULATE_EXCLUDE_ID, AUTO_POPULATE_FILTERED_ID),
    ):
        app.clientside_callback(
            ONCE_TYPING_PAUSES_JS.bind(FILTER_PAUSE_MS),
            Output(filtered_id, "data"),
            Input(filter_id, "value"),
            Input(exclude_id, "value"),
            prevent_initial_call=True,
        )


def register_chart_suggestions_callbacks(app: Dash) -> None:
    _register_filter_pauses(app)
    _register_auto_preview(app)
    _register_auto_populate(app)
    _register_suggestions(app)
    _register_suggestion_adds(app)
