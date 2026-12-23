"""
Paging and filtering of the experiment page's panels and charts. Pure logic, no Dash.

An experiment can hold hundreds of panels and thousands of charts, and every chart on screen costs a
fetch and a render, so the page only ever shows one *page* of panels (of the active tab) and, inside
each panel, one page of its charts. Both levels take a fuzzy filter -- panels by name, charts by the
metric or artifact keys they show -- so finding one doesn't mean paging through the rest.

`Paging` is everything about "which slice is showing" -- which tab, which panels are open, and which page
of panels and charts, and which runs of a comparison are hidden: it is the page URL's query (`?tab=`, `?open=`,
`?panels_q=`, `?panels_page=`, `?charts=`, `?run=`, `?hidden=`, see `Paging.query`) plus the viewer's page sizes (a cookie,
since the server needs them for the very first
render). Nothing here is ever saved to a view, so how one viewer browses a page never changes it for another.
"""

from __future__ import annotations

import json
import math
import typing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal

import pydantic

from dlboard.models import NO_DATA_COLUMNS, RenderContext
from dlboard.serve._pages._experiment._page_model import default_tab, group_panels_by_tab
from dlboard.serve._url import UrlState

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from dlboard import models

PanelsPerPage = Literal[5, 10, 20, 50]
ChartsPerPage = Literal[6, 12, 24, 48]

PANEL_SIZES: typing.Final = typing.get_args(PanelsPerPage)
"""The panels-per-page choices the UI offers -- the very values `PanelsPerPage` accepts, so they can't drift."""
CHART_SIZES: typing.Final = typing.get_args(ChartsPerPage)
"""The charts-per-page choices the UI offers, likewise."""

SIZES_COOKIE: typing.Final = "dlboard_page_sizes"
"""The cookie holding the viewer's `PageSizes`: a cookie rather than browser storage because the
server needs the sizes to render the page's very first response."""


def fuzzy_match(query: str, text: str) -> bool:
    """
    Whether every whitespace-separated token of `query` is a case-insensitive subsequence of `text`.

    So `"vl loss"` matches `"val/loss"` and `"train_loss"` alike; an empty query matches everything.
    """
    haystack = (
        text.casefold()
    )  # not `lower()`: `"µ".upper().lower()` is not `"µ"`, so a capital typed missed it
    return all(_is_subsequence(token, haystack) for token in query.casefold().split())


def _is_subsequence(needle: str, haystack: str) -> bool:
    remaining = iter(haystack)
    return all(char in remaining for char in needle)  # `in` on an iterator consumes up to the match


class PageSizes(UrlState, frozen=True, extra="ignore"):
    """How many panels per page, and charts per panel page, one viewer has chosen."""

    panels: PanelsPerPage = 10
    charts: ChartsPerPage = 12

    @classmethod
    def from_cookie(cls, raw: str | None) -> PageSizes:
        """Parse the `SIZES_COOKIE` value; a missing or malformed one just means the defaults."""
        try:
            return cls.model_validate_json(raw or "{}")
        except pydantic.ValidationError:
            return cls()


class ChartPaging(pydantic.BaseModel, frozen=True, extra="forbid"):
    """One panel's chart filter and which page of the filtered charts is showing."""

    q: str = ""
    page: int = pydantic.Field(default=1, ge=1)


_CHARTS_ADAPTER: typing.Final = pydantic.TypeAdapter(dict[str, ChartPaging])


def _load_json[T](value: str | T) -> pydantic.JsonValue | T:
    """A JSON query value (`?hidden=[3,7]`) parsed, for a `pydantic.BeforeValidator`; anything else is left for validation to judge."""
    return json.loads(value) if isinstance(value, str) else value


def _drop_default_charts(charts: dict[str, ChartPaging]) -> dict[str, ChartPaging]:
    """A panel at its defaults is the same as one that isn't mentioned, so two equal pagings compare equal."""
    return {name: paging for name, paging in charts.items() if paging != ChartPaging()}


class Paging(UrlState, frozen=True, extra="ignore", populate_by_name=True):
    """Which slice of the experiment page is showing. See the module docstring."""

    panel_q: str = pydantic.Field(default="", alias="panels_q")
    """Fuzzy filter on panel names, over the active tab's panels."""

    panel_page: int = pydantic.Field(default=1, ge=1, alias="panels_page")

    charts: Annotated[
        dict[str, ChartPaging],
        pydantic.BeforeValidator(_load_json),
        pydantic.AfterValidator(_drop_default_charts),
    ] = pydantic.Field(default_factory=dict)
    """Per panel (by name): its chart filter and page. A panel absent here is unfiltered, on page 1."""

    sizes: PageSizes = pydantic.Field(default_factory=PageSizes)

    tab: str | None = None
    """The tab being shown (`""` for the ungrouped one); `None`, or one with no panel left, shows `default_tab`'s."""

    open_panels: Annotated[tuple[str, ...] | None, pydantic.BeforeValidator(_load_json)] = pydantic.Field(
        default=None, alias="open"
    )
    """The panels open, by name; `None` until the viewer opens or closes one, which opens just the first."""

    focus: int | None = pydantic.Field(default=None, ge=1, alias="run")
    """
    The one run the charts draw instead of the view's, from a link to a run (`?run=`); `None` draws the view's own.

    Viewer state like the tab: it saves nothing and never makes a copy of a view, so following a link to a run changes
    what is drawn for you and no one else. A run that is not a live run of the experiment draws the view's as usual.
    """

    hidden: Annotated[frozenset[int], pydantic.BeforeValidator(_load_json)] = pydantic.Field(
        default_factory=frozenset
    )
    """
    The runs of a comparison the viewer has left out of the charts, by id.

    A viewer's choice of what to look at, like the tab: a link carries it, and hiding a run saves nothing and so never forks
    a comparison that is not the viewer's.
    """

    runs_drawn: frozenset[int] = pydantic.Field(default=frozenset(), exclude=True)
    """
    The runs the page draws: how many there are, a chart drawing a plot per run (a histogram's heatmaps)
    counts against the panel's charts per page, and which they are says whether a chart drawn before is still
    what the page shows (`drawn_as`). Never in a link nor sent to the browser: each request sets it afresh
    (`drawing`).
    """

    @classmethod
    def from_request(cls, query: Mapping[str, str], sizes_cookie: str | None) -> Paging:
        """Parse a page request; a malformed link just shows the first page rather than breaking the page."""
        return cls.model_validate({**query, "sizes": PageSizes.from_cookie(sizes_cookie)})

    @pydantic.computed_field
    @property
    def query(self) -> dict[str, str]:
        """
        The URL query parameters that reproduce this; one that is at its default is "" (and left out of the URL).

        Part of the serialized form, so `paging_side_effects.js` can mirror a paging store into the address
        bar without knowing the URL's shape itself.
        """
        return {
            "tab": self.tab or "",
            "open": json.dumps(list(self.open_panels)) if self.open_panels is not None else "",
            "panels_q": self.panel_q,
            "panels_page": str(self.panel_page) if self.panel_page > 1 else "",
            "charts": _CHARTS_ADAPTER.dump_json(self.charts, exclude_defaults=True).decode()
            if self.charts
            else "",
            "run": str(self.focus) if self.focus else "",
            "hidden": json.dumps(sorted(self.hidden)) if self.hidden else "",
        }

    def chart_paging(self, panel_name: str) -> ChartPaging:
        return self.charts.get(panel_name, ChartPaging())

    def shown_tab(self, panels: Sequence[models.PanelInstance[Any, Any]]) -> str:
        """The tab being shown: `tab`, if it still has a panel; otherwise `default_tab`'s."""
        return self.tab if self.tab in group_panels_by_tab(list(panels)) else default_tab(panels)

    def opened(self, panels: Sequence[models.PanelInstance[Any, Any]]) -> list[str]:
        """The panels open: `open_panels`, or just the first one until the viewer opens or closes any."""
        if self.open_panels is not None:
            return list(self.open_panels)
        return [panels[0].name] if panels else []

    def viewing(self, *, tab: str | None = None, open_panels: Sequence[str] | None = None) -> Paging:
        """A copy showing `tab` and/or with `open_panels` open; either left out stays as it is."""
        return self.model_copy(
            update={
                "tab": self.tab if tab is None else tab,
                "open_panels": self.open_panels if open_panels is None else tuple(open_panels),
            }
        )

    def normalized(self, panels: Sequence[models.PanelInstance[Any, Any]]) -> Paging:
        """
        A copy leaving out what is already the default -- `default_tab`, just the first panel open.

        So the URL only ever carries a choice the viewer made, and two pagings that show the same thing
        compare equal.
        """
        first_tab = default_tab(panels)
        default_open: list[str] = [panels[0].name] if panels else []
        return self.model_copy(
            update={
                "tab": None if self.shown_tab(panels) == first_tab else self.tab,
                "open_panels": None if self.opened(panels) == default_open else self.open_panels,
            }
        )

    def drawing(self, runs: frozenset[int]) -> Paging:
        """A copy for a page that draws `runs`, which decides how many of a panel's charts fit a page."""
        return self.model_copy(update={"runs_drawn": runs})

    def with_focus(self, run_id: int | None) -> Paging:
        """A copy drawing just the run `run_id`, or the view's own runs for `None`."""
        return self.model_copy(update={"focus": run_id})

    def with_hidden(self, run_ids: frozenset[int]) -> Paging:
        """A copy with exactly `run_ids` hidden."""
        return self.model_copy(update={"hidden": run_ids})

    def with_panels(self, *, q: str | None = None, page: int | None = None) -> Paging:
        """A copy with the panel filter and/or page replaced; a new filter goes back to the first page."""
        return self.model_copy(
            update={
                "panel_q": self.panel_q if q is None else q,
                "panel_page": page if page is not None else (1 if q is not None else self.panel_page),
            }
        )

    def with_sizes(
        self, *, panels: PanelsPerPage | None = None, charts: ChartsPerPage | None = None
    ) -> Paging:
        """A copy with the viewer's page size changed; a new size puts what it pages back on its first page."""
        paging = self
        if panels is not None:
            paging = paging.model_copy(
                update={"sizes": paging.sizes.model_copy(update={"panels": panels}), "panel_page": 1}
            )
        if charts is not None:
            paging = paging.model_copy(
                update={
                    "sizes": paging.sizes.model_copy(update={"charts": charts}),
                    "charts": {name: ChartPaging(q=chart.q) for name, chart in paging.charts.items()},
                }
            )
        return paging

    def with_charts(self, panel_name: str, chart_paging: ChartPaging) -> Paging:
        """A copy with one panel's chart filter and page replaced."""
        return self.model_copy(
            update={"charts": _drop_default_charts({**self.charts, panel_name: chart_paging})}
        )


@dataclass(frozen=True)
class Slice[T]:
    """One page of a sequence: its items, the (clamped) 1-based page number, and how many pages exist."""

    items: list[T]
    number: int
    total: int


def page_slice[T](items: Sequence[T], number: int, per_page: int) -> Slice[T]:
    """`items`' page `number`, clamped into range so a stale page number lands on the last page."""
    total = max(1, math.ceil(len(items) / per_page))
    number = min(max(number, 1), total)
    start = (number - 1) * per_page
    return Slice(list(items[start : start + per_page]), number, total)


def weighted_page_slice[T](items: Sequence[T], weights: Sequence[int], number: int, budget: int) -> Slice[T]:
    """
    `items`' page `number` (clamped into range) when each counts as its weight against a page's `budget`.

    Pages are filled in order, each with as many items as fit, and an item heavier than a whole page is a page of its own.
    With every weight 1 it is `page_slice`.
    """
    pages: list[list[T]] = [[]]
    used = 0
    for item, weight in zip(items, weights, strict=True):
        if pages[-1] and used + weight > budget:
            pages.append([])
            used = 0
        pages[-1].append(item)
        used += weight
    number = min(max(number, 1), len(pages))
    return Slice(pages[number - 1], number, len(pages))


def chart_search_keys(chart: models.ChartInstance[Any, Any]) -> set[str]:
    """
    What a chart's filter matches against: the metric, artifact and histogram keys it shows, and its chart type.

    Taken from the chart's `data_request` rather than any one chart type's own settings, so it works for every chart
    plugin. A chart of every metric (a table chart with no metric filter) is findable by its chart type alone.
    """
    request = chart.data_request()
    return {
        chart.chart_type,
        *(column for column in request.metrics if column not in NO_DATA_COLUMNS),
        *request.artifacts,
        *request.artifact_prefixes,
        *request.histograms,
    }


def chart_matches(chart: models.ChartInstance[Any, Any], query: str) -> bool:
    """Whether one of `chart`'s keys matches all of `query` -- never split across two keys."""
    return not query.strip() or any(fuzzy_match(query, key) for key in chart_search_keys(chart))


def next_panel_paging(  # noqa: PLR0913
    paging: Paging,
    *,
    q: str,
    pager_value: int | None,
    size: PanelsPerPage,
    chart_size: ChartsPerPage,
    tab_changed: bool,
) -> Paging:
    """
    `paging` after the panel controls report their current values.

    A new filter, page size or tab goes back to the first page. Otherwise it was the pager (`None` when
    there is none, because everything fits on one page).
    """
    if q != paging.panel_q:
        return paging.with_panels(q=q)
    if size != paging.sizes.panels:
        return paging.with_sizes(panels=size)
    if chart_size != paging.sizes.charts:
        return paging.with_sizes(charts=chart_size)
    if tab_changed:
        return paging.with_panels(page=1)
    return paging.with_panels(page=paging.panel_page if pager_value is None else pager_value)


def next_chart_paging(paging: Paging, *, filters: Mapping[str, str], pagers: Mapping[str, int]) -> Paging:
    """
    `paging` after the panels' chart filters and pagers report their values (by panel name).

    Whichever differs from what is stored is the change; a new filter goes back to the first page.
    A panel with no control for something (a pager when there is one page) keeps what it has.
    """
    for name in filters.keys() | pagers.keys():
        current = paging.chart_paging(name)
        q = filters.get(name, current.q)
        page = 1 if q != current.q else pagers.get(name, current.page)
        paging = paging.with_charts(name, ChartPaging(q=q, page=page))
    return paging


def visible_panels[P: models.PanelInstance[Any, Any]](
    panels: Sequence[P], tab: str, paging: Paging
) -> Slice[P]:
    """The page of `tab`'s panels `paging` shows, after its name filter."""
    matching = [p for p in panels if p.tab == tab and fuzzy_match(paging.panel_q, p.name)]
    return page_slice(matching, paging.panel_page, paging.sizes.panels)


def visible_open_panels(
    panels: Sequence[models.PanelInstance[Any, Any]], tab: str, paging: Paging
) -> list[str]:
    """The panels that are open and on the page `paging` shows -- the ones whose content gets rendered."""
    opened = set(paging.opened(panels))
    return [p.name for p in visible_panels(panels, tab, paging).items if p.name in opened]


def visible_chart_indexes(panel: models.PanelInstance[Any, Any], paging: Paging) -> Slice[int]:
    """
    The page of `panel`'s charts `paging` shows, after its filter, as indexes into `panel.charts`.

    Indexes rather than charts because everything addressing a chart (its component ids, edit and
    delete) goes by its position in the whole panel, which a filter or page must not change.
    """
    chart_paging = paging.chart_paging(panel.name)
    matching = [i for i, chart in enumerate(panel.charts) if chart_matches(chart, chart_paging.q)]
    # A chart drawing a plot per run (a histogram's heatmaps) counts each against the page, so no page draws more plots.
    context = RenderContext(columns=panel.grid_columns, page_size=paging.sizes.charts)
    runs = max(len(paging.runs_drawn), 1)
    weights = [panel.charts[i].plots(runs, context) for i in matching]
    return weighted_page_slice(matching, weights, chart_paging.page, paging.sizes.charts)


def reveal(
    panels: Sequence[models.PanelInstance[Any, Any]],
    paging: Paging,
    *,
    panel_name: str,
    chart_id: str | None = None,
) -> Paging:
    """
    `paging`, moved to wherever puts `panel_name` (and `chart_id` within it) on screen.

    A filter that would hide the target is cleared. Only for the *position* -- opening the panel and
    switching to its tab is the page settings' business, not this. A name or id nothing matches leaves
    `paging` as it was.
    """
    panel = next((p for p in panels if p.name == panel_name), None)
    if panel is None:
        return paging
    if not fuzzy_match(paging.panel_q, panel.name):
        paging = paging.with_panels(q="")
    siblings = [p.name for p in panels if p.tab == panel.tab and fuzzy_match(paging.panel_q, p.name)]
    paging = paging.with_panels(page=siblings.index(panel.name) // paging.sizes.panels + 1)

    index = next((i for i, chart in enumerate(panel.charts) if chart.id == chart_id), None)
    if index is None:
        return paging
    query = paging.chart_paging(panel.name).q
    if not chart_matches(panel.charts[index], query):
        query = ""
    shown = [i for i, chart in enumerate(panel.charts) if chart_matches(chart, query)]
    return paging.with_charts(
        panel.name, ChartPaging(q=query, page=shown.index(index) // paging.sizes.charts + 1)
    )
