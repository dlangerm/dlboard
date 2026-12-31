"""
A picture's layers and what shows them: `_picture_loads.js`, `_layered_picture.js`, `_layer_legend.js`, `_picture_viewer.js`,
`image_series_grid.js` and `table_chart_cells.js`.
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from dlboard.client.artifacts.overlay import DEFAULT_CLASS_COLORS, DEFAULT_MASK_OPACITY
from dlboard.conftest import SCRIPT_ORIGIN
from dlboard.plugins.charts import _layers
from dlboard.plugins.charts._picture_viewer import _ASSETS as _VIEWER_ASSETS
from dlboard.plugins.charts.image_series import _GRID_HELPER_PATH, _GridLayout, _ImageSeriesData
from dlboard.plugins.charts.table_chart import _CELLS_PATH
from dlboard.serve._pages._experiment import _panel_area

if TYPE_CHECKING:
    from playwright.sync_api import Page

    from dlboard.conftest import ScriptPage

_PICTURE = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='40' height='20'/%3E"
"""A picture 40 by 20 pixels, which loads with no server behind it."""
_VIEW_STATE_JS = Path(_panel_area.__file__).with_name("chart_view_state.js")
_ONE_PAGE = settings(max_examples=20, suppress_health_check=[HealthCheck.function_scoped_fixture])


@pytest.fixture
def layered(script_page: ScriptPage) -> ScriptPage:
    """The page with the layer scripts in, as an image chart's page has them: the layers', the legend's, the view's."""
    script_page.page.evaluate(
        "(defaults) => { window.dlMaskDefaults = defaults; }",
        {"DEFAULT_CLASS_COLORS": list(DEFAULT_CLASS_COLORS), "DEFAULT_MASK_OPACITY": DEFAULT_MASK_OPACITY},
    )
    script_page.load(
        _layers._LOADS_PATH, _layers._SCRIPT_PATH, *(path for path in _VIEWER_ASSETS if path.suffix == ".js")
    )
    script_page.load(_VIEW_STATE_JS)
    return script_page


def _layer(name: str, kind: str = "shapes") -> dict[str, str]:
    url = _PICTURE if kind == "picture" else f"{SCRIPT_ORIGIN}/overlays/{name}"
    return {"url": url, "kind": kind, "layer": name}


_PUT_PICTURE = """(html) => {
    document.body.innerHTML = html;
    const picture = document.querySelector("img");
    picture.src = picture.dataset.src;
    return picture.decode();
}"""


def _put_picture(page: Page, inside: str = "") -> None:
    """A picture, loaded, with an element to draw its layers into (`#layer`), in `inside`'s markup if any."""
    holder = f'<img data-src="{_PICTURE}"><div id="layer" class="dl-image-series-overlay" data-dl-instance="c1"></div>'
    page.evaluate(_PUT_PICTURE, inside.replace("{}", holder) if inside else holder)


_SHOW = """([layers, style]) => window.dlLayeredPicture.show(
    document.getElementById("layer"), document.querySelector("img"), document.querySelector("img").src, layers, () => style,
)"""
_DRAWN = """() => [...document.querySelectorAll("#layer > .dl-image-series-layer")].map((holder) => ({
    layer: holder.dataset.dlLayer,
    failed: holder.hasAttribute("data-dl-failed"),
    hidden: holder.hidden,
    opacity: holder.style.opacity,
    outlines: [...holder.querySelectorAll("svg > g > :first-child")].map((outline) => outline.tagName),
    classes: holder.dlClasses ?? null,
}))"""


_LOADS = """() => {
    document.body.innerHTML = `<div id="near" style="height: 10px"></div><div id="far" style="margin-top: 5000px; height: 10px"></div>`;
    window.dlAsked = [];
    window.dlDone = {};
    window.dlAsk = (name, what, frame = "near") => {
        const box = document.getElementById(frame);
        const element = document.getElementById(name) ?? box.appendChild(Object.assign(document.createElement("i"), { id: name }));
        window.dlPictureLoads.queue(element, box, () => {
            window.dlAsked.push(what);
            return new Promise((done) => { window.dlDone[what] = done; });
        });
    };
}"""


def test_pictures_are_loaded_a_few_at_a_time_each_only_as_last_asked_for(layered: ScriptPage) -> None:
    page = layered.page
    page.evaluate(_LOADS)
    page.evaluate("() => { for (let i = 0; i < 9; i++) window.dlAsk(`p${i}`, `p${i} at 0`); }")
    page.wait_for_function("window.dlAsked.length === 6")
    # The slider moves on twice: those being loaded are left to finish, and none asks for the step in between.
    page.evaluate(
        "() => { for (const at of [1, 2]) for (let i = 0; i < 9; i++) window.dlAsk(`p${i}`, `p${i} at ${at}`); }"
    )
    page.evaluate("() => { p7.remove(); window.dlPictureLoads.forget(p8); }")
    assert page.evaluate("window.dlAsked") == [f"p{i} at 0" for i in range(6)]

    page.evaluate("() => window.dlDone['p3 at 0']()")
    page.wait_for_function("window.dlAsked.length === 7")
    page.evaluate("() => { for (const done of Object.values(window.dlDone)) done(); }")
    page.wait_for_function("window.dlAsked.length === 13")
    assert sorted(page.evaluate("window.dlAsked.slice(6)")) == [f"p{i} at 2" for i in range(7)]


def test_a_picture_out_of_view_is_loaded_once_scrolled_to(layered: ScriptPage) -> None:
    page = layered.page
    page.evaluate(_LOADS)
    page.evaluate("() => { window.dlAsk('a', 'below', 'far'); window.dlAsk('b', 'here'); }")
    page.wait_for_function("window.dlAsked.length === 1")
    page.wait_for_timeout(100)
    assert page.evaluate("window.dlAsked") == ["here"]

    page.evaluate("() => far.scrollIntoView()")
    page.wait_for_function("window.dlAsked.includes('below')")


def test_each_layer_is_drawn_in_order_and_one_that_cannot_be_says_so(layered: ScriptPage) -> None:
    page = layered.page
    layered.serve(
        "overlays",
        {
            "shapes": {
                "shapes": [
                    {
                        "kind": "box",
                        "x": 0.1,
                        "y": 0.1,
                        "width": 0.5,
                        "height": 0.5,
                        "label": "cat",
                        "color": "#ff0000",
                    },
                    {
                        "kind": "polygon",
                        "points": [[0, 0], [1, 0], [0, 1]],
                        "label": None,
                        "color": "#00ff00",
                    },
                    {
                        "kind": "mask",
                        "shape": [2, 4],
                        "data": [4, 0, 2, 1, 2, 2],
                        "classnames": {"2": "road"},
                    },
                ]
            }
        },
    )
    _put_picture(page)
    layers = [
        _layer("shapes"),
        _layer("gone"),
        _layer("odd", kind="sparkles"),
        _layer("photo", kind="picture"),
    ]

    page.evaluate(_SHOW, [layers, {"hidden": False, "opacity": 0.5}])
    page.wait_for_function("document.querySelectorAll('#layer [data-dl-failed]').length === 2")
    page.wait_for_function("document.querySelector('#layer [data-dl-layer=shapes] svg')")

    drawn = page.evaluate(_DRAWN)
    assert [(layer["layer"], layer["failed"], layer["opacity"]) for layer in drawn] == [
        ("shapes", False, "0.5"),
        ("gone", True, "0.5"),
        ("odd", True, ""),  # a kind nothing draws: empty, so nothing to style
        ("photo", False, "0.5"),
    ]
    assert drawn[0]["outlines"] == ["rect", "polygon", "image"]
    assert drawn[0]["classes"] == [
        {"label": "cat", "color": "#ff0000"},
        {"label": "class 1", "color": DEFAULT_CLASS_COLORS[0]},
        {"label": "road", "color": DEFAULT_CLASS_COLORS[1]},
    ]


def test_a_hidden_layer_is_fetched_only_once_shown_and_a_request_only_once(layered: ScriptPage) -> None:
    page = layered.page
    asked = layered.serve("overlays", {"shapes": {"shapes": []}})
    _put_picture(page)

    for _ in range(2):
        page.evaluate(_SHOW, [[_layer("shapes")], {"hidden": True, "opacity": 1}])
    page.wait_for_timeout(50)
    assert asked == []

    page.evaluate(
        "() => window.dlLayeredPicture.applyStyle(document.querySelector('#layer > div'), { hidden: false, opacity: 1 })"
    )
    page.wait_for_function("document.querySelector('#layer svg')")
    assert asked == ["shapes"]


_EXAMPLE = itertools.count()


@_ONE_PAGE
@given(
    runs=st.lists(st.tuples(st.integers(1, 3), st.integers(0, 3)), min_size=1, max_size=5),
    named=st.dictionaries(st.integers(0, 3).map(str), st.sampled_from(["road", "sky"]), max_size=2),
    colored=st.booleans(),
)
def test_a_masks_legend_lists_each_class_it_draws_in_its_color(
    layered: ScriptPage, runs: list[tuple[int, int]], named: dict[str, str], colored: bool
) -> None:
    page = layered.page
    name = f"mask-{next(_EXAMPLE)}"
    colors = {"1": "#111111", "3": "#333333"} if colored else None
    mask = {"kind": "mask", "shape": [1, sum(n for n, _ in runs)], "data": [v for run in runs for v in run]}
    page.unroute(f"{SCRIPT_ORIGIN}/overlays/*")
    layered.serve("overlays", {name: {"shapes": [{**mask, "classnames": named, "colors": colors}]}})
    _put_picture(page)

    page.evaluate(_SHOW, [[_layer(name)], {"hidden": False, "opacity": 1}])
    page.wait_for_function("document.querySelector('#layer > div').dlClasses")

    def color(class_id: int) -> str | None:
        if colors is not None:
            return colors.get(str(class_id))
        return DEFAULT_CLASS_COLORS[(class_id - 1) % len(DEFAULT_CLASS_COLORS)] if class_id else None

    expected = {
        named.get(str(class_id), f"class {class_id}"): drawn
        for class_id in sorted({class_id for _, class_id in runs})
        if (drawn := color(class_id))
    }
    classes: object = page.evaluate(_DRAWN)[0]["classes"]
    assert classes == [{"label": label, "color": drawn} for label, drawn in expected.items()]


_CHART = """
<div class="dl-layered-chart" data-dl-instance="c1" data-dl-view-key="{key}" data-dl-defaults='{defaults}'>
    <div class="dl-image-series-thumb">{{}}<div class="dl-layer-legend" data-dl-instance="c1"></div></div>
</div>
"""
_LEGEND = """() => ({
    rows: [...document.querySelectorAll(".dl-layer-row")].map((row) => [
        row.querySelector(".dl-layer-name").textContent,
        row.querySelector(".dl-layer-toggle").getAttribute("aria-pressed") === "true",
    ]),
    hidden: [...document.querySelectorAll("#layer > div")].map((holder) => holder.hidden),
    overlays: document.querySelector(".dl-layer-eye").getAttribute("aria-pressed") === "true",
    open: document.querySelector(".dl-layer-legend").hasAttribute("data-dl-open"),
})"""


def _chart(page: Page, hidden: dict[str, bool], key: str = "card-1") -> None:
    """A chart with picture layers named by `hidden`, each hidden or not by default, shown over its thumbnail."""
    defaults = {name: {"hidden": off, "opacity": 1, "label": name.title()} for name, off in hidden.items()}
    _put_picture(page, _CHART.format(key=key, defaults=json.dumps(defaults)))
    page.evaluate(
        """(layers) => {
            const layer = document.getElementById("layer");
            window.dlLayerLegend.show(layer, document.querySelector("img"), document.querySelector("img").src, layers);
        }""",
        [_layer(name, kind="picture") for name in hidden],
    )


def test_the_legend_shows_hides_and_folds_and_keeps_only_a_layer_change_as_the_viewers(
    layered: ScriptPage,
) -> None:
    page = layered.page
    _chart(page, {"boxes": False, "masks": True})
    assert page.evaluate(_LEGEND) == {
        "rows": [["Boxes", True], ["Masks", False]],
        "hidden": [False, True],
        "overlays": True,
        "open": False,
    }

    page.click(".dl-layer-row[data-dl-layer=masks] .dl-layer-toggle")
    page.click(".dl-layer-eye")
    page.click(".dl-layer-title")

    assert page.evaluate(_LEGEND) == {
        "rows": [["Boxes", True], ["Masks", True]],
        "hidden": [True, True],  # every overlay hidden, though each is still on
        "overlays": False,
        "open": True,
    }
    assert page.evaluate("window.dlChartViewState.read('card-1')") == {"layers": {"masks": {"hidden": False}}}


@_ONE_PAGE
@given(hidden=st.lists(st.booleans(), min_size=1, max_size=4), pick=st.integers(0, 3))
def test_soloing_a_layer_shows_it_alone_and_soloing_it_again_shows_every_one(
    layered: ScriptPage, hidden: list[bool], pick: int
) -> None:
    page = layered.page
    names = [f"layer{i}" for i in range(len(hidden))]
    name = names[pick % len(names)]
    _chart(page, dict(zip(names, hidden, strict=True)), key=f"card-{next(_EXAMPLE)}")
    toggle = f".dl-layer-row[data-dl-layer={name}] .dl-layer-toggle"
    alone, every = [other != name for other in names], [False] * len(names)

    page.click(toggle, modifiers=["Shift"])
    first: list[bool] = page.evaluate(_LEGEND)["hidden"]
    page.click(toggle, modifiers=["Shift"])

    # Shown alone already, it is every layer that comes first.
    assert [first, page.evaluate(_LEGEND)["hidden"]] == (
        [every, alone] if hidden == alone else [alone, every]
    )


def test_holding_a_picture_peeks_under_its_layers_and_letting_go_is_not_a_click(layered: ScriptPage) -> None:
    page = layered.page
    _chart(page, {"boxes": False})
    page.evaluate("() => document.addEventListener('click', () => { window.dlClicked = true; })")
    box = page.locator(".dl-image-series-thumb > img").bounding_box()
    assert box is not None

    page.mouse.move(box["x"] + 5, box["y"] + 5)
    page.mouse.down()
    page.wait_for_function("document.querySelector('.dl-layered-chart').hasAttribute('data-dl-peek')")
    page.mouse.up()

    assert not page.evaluate("document.querySelector('.dl-layered-chart').hasAttribute('data-dl-peek')")
    assert not page.evaluate("window.dlClicked === true")


_VIEWER = f"""
<span class="dl-view-title" data-dl-instance="c1">
    <span class="dl-view-chart">key</span><span class="dl-view-run"></span><span class="dl-view-step"></span>
</span>
<div class="dl-view-tags" data-dl-instance="c1"></div>
<div class="dl-image-series-viewer" data-dl-instance="c1" style="width: 400px; height: 200px; position: relative"
    data-dl-picture='{json.dumps({"type": "picture", "instance": "c1"})}'>
    <div class="dl-zoom-content">{{}}</div>
    <div class="dl-zoom-controls"></div>
    <button class="dl-view-nav dl-view-prev">&lt;</button><button class="dl-view-nav dl-view-next">&gt;</button>
</div>
<div class="dl-view-timeline" data-dl-instance="c1"></div>
"""
_LAYOUT = _GridLayout(
    runs=["1", "2"],
    page_size=2,
    columns=2,
    height=100,
    native_size=False,
    layered=False,
    tagged=False,
    thumbnail_query="size=thumbnail",
)
_IMAGES = _ImageSeriesData(
    per_run_steps={"1": [0, 5, 10], "2": [5]},
    per_run_urls={
        "1": {"0": f"{_PICTURE}#0", "5": f"{_PICTURE}#5", "10": f"{_PICTURE}#10"},
        "2": {"5": _PICTURE},
    },
    per_run_captions={"1": {"5": "epoch 2"}},
    per_run_tags={"1": {"5": {"epoch": "2"}}},
    per_run_names={"1": "first", "2": "second"},
    per_run_swatches={"1": "dl-swatch-1", "2": "dl-swatch-2"},
    x_axis="step",
    grid=_LAYOUT,
).model_dump(mode="json")
_SLIDER = {"type": "dl-step-slider", "chart": "image", "instance": "c1"}
_VIEW = """() => ({
    title: [...document.querySelectorAll(".dl-view-title > span")].map((part) => [part.className, part.textContent]),
    tags: [...document.querySelectorAll(".dl-view-tags tr")].map((row) => [...row.children].map((cell) => cell.textContent)),
    timeline: document.querySelector(".dl-timeline-label").textContent,
    prev: document.querySelector(".dl-view-prev").disabled,
    next: document.querySelector(".dl-view-next").disabled,
    level: document.querySelector(".dl-zoom-level").textContent,
})"""


def _open(page: Page, run: str, step: int) -> None:
    page.evaluate(
        "([data, run, step]) => window.dlPictureViewer.open('c1', data, run, step)", [_IMAGES, run, step]
    )


def test_the_enlarged_view_shows_the_runs_picture_at_the_step_with_where_it_is(layered: ScriptPage) -> None:
    page = layered.page
    _put_picture(page, _VIEWER)

    _open(page, "1", 5)
    page.wait_for_function("window.dlSetProps.length > 0")

    assert page.evaluate(_VIEW) == {
        "title": [
            ["dl-view-chart", "key"],
            ["dl-view-run dl-swatch-1", "first"],
            ["dl-view-step", "step 5"],
        ],
        "tags": [["epoch", "2"]],
        "timeline": "step 5",
        "prev": False,
        "next": False,
        "level": "1000%",  # 40 by 20 fitted to 400 by 200
    }
    assert layered.set_props == [({"type": "picture", "instance": "c1"}, {"src": f"{_PICTURE}#5"})]


def test_the_keys_move_along_the_steps_from_where_the_view_is_going_and_along_the_runs(
    layered: ScriptPage,
) -> None:
    page = layered.page
    _put_picture(page, _VIEWER)
    _open(page, "1", 0)
    assert page.evaluate(_VIEW)["prev"]

    page.keyboard.press("ArrowRight")
    page.keyboard.press(
        "ArrowRight"
    )  # while the first is cooling down: sent once it has, from where the first went
    page.keyboard.press("ArrowDown")
    page.wait_for_function(
        f"window.dlSetProps.filter(([id]) => id.type === '{_SLIDER['type']}').length === 2"
    )

    moves = [(id_, props) for id_, props in layered.set_props if id_ != {"type": "picture", "instance": "c1"}]
    assert moves == [
        (_SLIDER, {"value": 5}),
        ({"type": "image-series-modal-run", "instance": "c1"}, {"data": "2"}),
        (_SLIDER, {"value": 10}),
    ]


def test_the_zoom_controls_go_to_the_pictures_own_size_and_back_to_fit(layered: ScriptPage) -> None:
    page = layered.page
    _put_picture(page, _VIEWER)
    _open(page, "1", 5)

    page.click(".dl-zoom-native")
    native: str = page.evaluate(_VIEW)["level"]
    page.click(".dl-zoom-fit")

    assert (native, page.evaluate(_VIEW)["level"]) == ("100%", "1000%")


@settings(max_examples=60, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(steps=st.lists(st.integers(0, 9), min_size=1, unique=True).map(sorted), step=st.integers(-1, 10))
def test_a_run_shows_its_latest_step_at_or_before_the_sliders_else_its_first(
    layered: ScriptPage, steps: list[int], step: int
) -> None:
    shown = layered.page.evaluate(
        "([steps, step]) => window.dlPictureViewer.stepOf({ per_run_steps: { r: steps } }, 'r', step)",
        [steps, step],
    )

    assert shown == max((at for at in steps if at <= step), default=steps[0])


_GRID = '<div id=\'{"instance":"c1","type":"image-series-grid"}\' class="dl-image-series-grid" data-dl-columns="3"></div>'
_THUMBS = """() => [...document.querySelectorAll(".dl-image-series-run")].map((block) => ({
    name: block.querySelector(".dl-image-series-run-name").textContent,
    swatch: block.querySelector(".dl-image-series-run-name").className,
    src: block.querySelector("img").getAttribute("src"),
    caption: block.querySelector(".dl-image-series-caption")?.textContent ?? null,
}))"""


@pytest.fixture
def grid(layered: ScriptPage) -> ScriptPage:
    """The page with an image chart's grid in, empty."""
    layered.load(_GRID_HELPER_PATH)
    layered.page.evaluate("(html) => { document.body.innerHTML = html; }", _GRID)
    return layered


def _draw(page: Page, step: int, page_number: int | None, **layout: object) -> None:
    grid = _GridLayout.model_validate({**_LAYOUT.model_dump(), **layout})
    data = {**_IMAGES, "grid": grid.model_dump(mode="json")}
    page.evaluate(
        "([data, step, page]) => window.dlImageSeriesGrid.draw('c1', data, step, page)",
        [data, step, page_number],
    )


def test_the_grid_shows_a_page_of_runs_each_at_its_step_and_rebuilds_only_for_another_page(
    grid: ScriptPage,
) -> None:
    page = grid.page
    _draw(page, 10, 1, tagged=True)
    page.evaluate("() => { document.querySelector('.dl-image-series-run').dlKept = true; }")
    _draw(page, 5, None, tagged=True)
    page.wait_for_function("() => !document.querySelector('[data-dl-loading]')")

    swatch = "dl-image-series-run-name dl-swatch-"
    assert page.evaluate(_THUMBS) == [
        {
            "name": "first",
            "swatch": f"{swatch}1",
            "src": f"{_PICTURE}#5&size=thumbnail",
            "caption": "epoch 2",
        },
        {"name": "second", "swatch": f"{swatch}2", "src": f"{_PICTURE}&size=thumbnail", "caption": ""},
    ]
    assert page.evaluate(
        "document.querySelector('.dl-image-series-run').dlKept === true"
    )  # moved, not rebuilt
    assert (
        page.evaluate("document.querySelector('.dl-image-series-grid').style.getPropertyValue('--sg-cols')")
        == "2"
    )

    _draw(page, 10, 2, page_size=1)
    assert [thumb["name"] for thumb in page.evaluate(_THUMBS)] == ["second"]


def test_a_thumbnail_whose_window_has_not_arrived_spins_over_the_picture_it_keeps(grid: ScriptPage) -> None:
    """It kept another step's picture with nothing to say so: out of step with the slider until its window came."""
    page = grid.page
    pending = {**_IMAGES, "per_run_urls": {**_IMAGES["per_run_urls"], "1": {"5": f"{_PICTURE}#5"}}}
    first = "document.querySelector('.dl-image-series-thumb')"
    draw = "([data, step]) => window.dlImageSeriesGrid.draw('c1', data, step, 1)"

    page.evaluate(draw, [{**pending, "grid": _LAYOUT.model_dump(mode="json")}, 5])
    page.wait_for_function(f"() => !{first}.hasAttribute('data-dl-loading')")
    page.evaluate(draw, [{**pending, "grid": _LAYOUT.model_dump(mode="json")}, 10])
    kept = page.evaluate(
        f"() => [{first}.querySelector('img').getAttribute('src'), {first}.hasAttribute('data-dl-loading')]"
    )
    _draw(page, 10, 1)

    assert kept == [f"{_PICTURE}#5&size=thumbnail", True]
    page.wait_for_function(f"() => !{first}.hasAttribute('data-dl-loading')")
    assert (
        page.evaluate(f"() => {first}.querySelector('img').getAttribute('src')")
        == f"{_PICTURE}#10&size=thumbnail"
    )


def test_a_thumbnail_clicked_opens_the_enlarged_view_on_its_run(grid: ScriptPage) -> None:
    _draw(grid.page, 5, 1)

    grid.page.locator(".dl-image-series-thumb").nth(1).dispatch_event("click")

    assert grid.set_props == [
        ({"instance": "c1", "type": "image-series-modal-run"}, {"data": "2"}),
        ({"instance": "c1", "type": "image-series-modal"}, {"opened": True}),
    ]


_RENDER_CELL = """(cell) => {
    const host = document.createElement("div");
    document.getElementById("cell").replaceChildren(host);
    const props = { data: { f__link: cell }, colDef: { field: "f" } };
    const link = window.React.createElement(window.dashAgGridComponentFunctions.DlboardArtifactLink, props);
    ReactDOM.flushSync(() => ReactDOM.createRoot(host).render(link));
}"""
_TABLE_PICTURE: dict[str, object] = {
    "href": _PICTURE,
    "layers": [],
    "title": "key",
    "run": "first",
    "swatch": "dl-swatch-1",
    "step": 3,
    "tags": {},
}


@pytest.fixture
def cells(layered: ScriptPage) -> ScriptPage:
    """The page with a table chart's cell renderer in, and a cell to draw it into."""
    layered.load_react()
    layered.load(_CELLS_PATH)
    layered.page.evaluate(
        '() => { document.body.innerHTML = \'<div class="dl-layered-chart" data-dl-instance="t1"><div id="cell"></div></div>\'; }'
    )
    return layered


def test_a_cell_links_a_file_by_its_name_and_draws_a_picture_with_its_layers(cells: ScriptPage) -> None:
    page = cells.page
    page.evaluate(_RENDER_CELL, {"href": f"{SCRIPT_ORIGIN}/a.txt", "name": "<b>a.txt</b>", "picture": None})
    link = f'<a href="{SCRIPT_ORIGIN}/a.txt" target="_blank" rel="noopener noreferrer">&lt;b&gt;a.txt&lt;/b&gt;</a>'
    assert page.inner_html("#cell > div") == link  # a file's name is text, never markup

    page.evaluate(
        _RENDER_CELL, {"href": f"{SCRIPT_ORIGIN}/p.png", "name": "p.png", "picture": _TABLE_PICTURE}
    )
    page.wait_for_function(
        "document.querySelector('#cell .dl-image-series-overlay').dataset.dlInstance === 't1'"
    )
    assert page.get_attribute("#cell img", "alt") == "p.png"


@pytest.mark.parametrize(("modifier", "enlarged"), [(None, True), ("ctrlKey", False)])
def test_a_thumbnail_clicked_opens_it_in_the_tables_enlarged_view_unless_asked_for_a_tab(
    cells: ScriptPage, modifier: str | None, enlarged: bool
) -> None:
    cells.page.evaluate(
        _RENDER_CELL, {"href": f"{SCRIPT_ORIGIN}/p.png", "name": "p.png", "picture": _TABLE_PICTURE}
    )

    cells.page.dispatch_event("#cell a", "click", {"button": 0, **({modifier: True} if modifier else {})})

    assert cells.set_props == (
        [
            ({"type": "table-chart-shown", "instance": "t1"}, {"data": _TABLE_PICTURE}),
            ({"type": "table-chart-modal", "instance": "t1"}, {"opened": True}),
        ]
        if enlarged
        else []
    )
