// Generated from the models the server sends the browser by `dlboard/tests/browser_types_test.py`: run that
// test to write it again, never edit it.

/** One panel's chart filter and which page of the filtered charts is showing. */
interface ChartPaging {
    q: string;
    page: number;
}

/** The chunk on show, of which run: what the browser fetches and draws, and what Older and Newer read beside. */
interface ConsoleShown {
    experiment_id: number;
    run_id: number;
    key: string;
    step: number;
    url: string;
    tags: Record<string, JsonValue>;
    first_step: number;
    last_step: number;
    way: PageWay | null;
}

/** A layer to draw over one picture, as the browser is told it: which file it is, and what kind of layer. */
interface DrawnLayer {
    url: string;
    kind: LayerKind;
    layer: string;
}

/** How an image chart's thumbnails are laid out, for the browser that builds them (`image_series_grid.js`). */
interface ImageGridLayout {
    runs: string[];
    page_size: number;
    columns: number;
    height: number;
    native_size: boolean;
    layered: boolean;
    tagged: boolean;
    thumbnail_query: string;
}

/** What an image chart's browser side draws it from (`image_series_grid.js`, `_picture_viewer.js`). */
interface ImageSeriesData {
    per_run_urls: Record<string, Record<string, string>>;
    per_run_captions: Record<string, Record<string, string>>;
    per_run_tags: Record<string, Record<string, Record<string, string>>>;
    overlays: Record<string, DrawnLayer[]>;
    per_run_steps: Record<string, number[]>;
    per_run_names: Record<string, string>;
    per_run_swatches: Record<string, string>;
    x_axis: string;
    grid: ImageGridLayout;
}

type JsonValue = unknown;

/** How a browser draws an artifact as a layer over a picture, for what a file's extension cannot say. */
type LayerKind = "shapes" | "picture";

/** How many panels per page, and charts per panel page, one viewer has chosen. */
interface PageSizes {
    panels: 5 | 10 | 20 | 50;
    charts: 6 | 12 | 24 | 48;
}

/** Where a pager button goes from the chunk on show: a chunk back or on, or to the run's first or newest. */
type PageWay = "oldest" | "older" | "newer" | "newest";

/** Which slice of the experiment page is showing. See the module docstring. */
interface Paging {
    panel_q: string;
    panel_page: number;
    charts: Record<string, ChartPaging>;
    sizes: PageSizes;
    tab: string | null;
    open_panels: string[] | null;
    focus: number | null;
    hidden: number[];
    /** The URL query parameters that reproduce this; one that is at its default is "" (and left out of the URL). */
    query: Record<string, string>;
}

/** One colour a run is pinned in, as a grid cell draws it (`DlboardPins` in `grid_cell_components.js`). */
interface PinCell {
    color: PinColor;
    css: string;
    who: string[];
    mine: boolean;
}

/** Which of a user's pins on a run this is: plain, or one of nine colours that keep teams' sets apart. */
type PinColor = "plain" | "red" | "orange" | "yellow" | "green" | "teal" | "blue" | "violet" | "pink" | "gray";

/** What the browser draws a chart from (`plotly_chart.js`). */
interface PlotlyChartData {
    remote: RemoteResources;
    runs: Record<string, PlotlyRunFigures>;
    order: number[];
    steps: number[];
    theme: Record<string, unknown> | null;
    keep_view: boolean;
    template: string | null;
    data_steps: StreamMode | null;
    thinned: number;
}

interface PlotlyRunFigures {
    name: string;
    swatch: string;
    color: string;
    dash: string;
    urls: Record<string, string>;
    metric_steps: number[];
    metrics: Record<string, (number | null)[]>;
}

/** What a logged figure may load from other servers when it is drawn (#622): by default, nothing. */
interface RemoteResources {
    remote_resources: boolean;
    map_tiles: string | null;
}

/** Which steps of the data streamed into a template a chart draws. */
type StreamMode = "accumulate" | "latest" | "scrub";

/** A picture in a cell, as its thumbnail draws it and the enlarged view shows it (`_picture_viewer.js`'s `show`). */
interface ViewedPicture {
    href: string;
    layers: DrawnLayer[];
    title: string;
    run: string;
    swatch: string;
    step: number | null;
    tags: Record<string, string>;
}

/** What a script is bound to by `CardQuery.url_params()`: each field's query param. */
type CardQueryParams = Record<"q" | "page", string>;

/** What a script is bound to by `CompareQuery.url_params()`: each field's query param. */
type CompareQueryParams = Record<"runs" | "mode" | "search" | "page", string>;

/** What a script is bound to by `PinFilter.url_params()`: each field's query param. */
type PinFilterParams = Record<"colors" | "pinned_by" | "experiment" | "q" | "page", string>;
