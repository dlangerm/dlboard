// Generated from the models the server sends the browser by `dlboard/tests/browser_types_test.py`: run that
// test to write it again, never edit it.

/** One median line of the chart, as its tooltip reads it: the spread at each of its steps, and which traces draw it. */
interface BandLine {
    label: string;
    color: string;
    dash: string;
    steps: number[];
    count: number[];
    minimum: number[];
    p25: number[];
    median: number[];
    p75: number[];
    maximum: number[];
    mean: number[] | null;
    minimum_key: string[];
    maximum_key: string[];
    outer: number;
    inner: number;
    strokes: number[];
}

/** One panel's chart filter and which page of the filtered charts is showing. */
interface ChartPaging {
    q: string;
    page: number;
}

/** Charts that something is asked of together, by id. */
interface ChartsRequest {
    charts: string[];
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

/** What a band's values are, one for each of which it counts. */
type Counted = "metrics" | "values";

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

/** The run a line is of, as its hover card names it. */
interface LineRun {
    name: string;
    color: string;
    value: number;
}

/** What an overlay's file holds, as the image chart's browser side reads it: its shapes, and nothing else. */
interface Overlay {
    shapes: (OverlayBox | OverlayPolyline | OverlayPolygon | OverlayMask)[];
}

/** An axis-aligned rectangle, from its top-left corner, as `Fraction`s of the picture's size. */
interface OverlayBox {
    kind: "box";
    x: number;
    y: number;
    width: number;
    height: number;
    label: string | null;
    color: string;
}

/** A mask drawn over a picture: each pixel's class ID, run-length encoded, and the color of each class. */
interface OverlayMask {
    kind: "mask";
    encoding: "rle";
    /** The picture's height and width, which the mask covers pixel for pixel in C order (row by row). */
    shape: [number, number];
    /** List of alternating N,I where N is the number of elements and I is the ID common to them. */
    data: number[];
    /** The color each class ID is drawn in. An ID with none is left see-through, so a background class stays clear. Leave this out for the default: ID 0 is clear and every other ID takes a color of `DEFAULT_CLASS_COLORS`. */
    colors: Record<string, string> | null;
    /** The name of each class ID, for a legend. */
    classnames: Record<string, string> | null;
    /** How opaque the colored classes are, from 0 (invisible) to 1, so the picture shows through them. */
    opacity: number;
}

/** A `Polyline` that is closed: the last point joins back to the first, so it outlines an area. */
interface OverlayPolygon {
    kind: "polygon";
    points: Point[];
    label: string | null;
    color: string;
}

/** An open line through `points`, each a `Point` (`Fraction`s of the picture's size). */
interface OverlayPolyline {
    kind: "polyline";
    points: Point[];
    label: string | null;
    color: string;
}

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

/** What a panel's actions button carries for its menu: the panel, and its settings. */
interface PanelActions {
    panel: string;
    settings: PanelSettings;
}

/** What a panel's actions menu asks of the page, other than a change to the panel's settings. */
type PanelCommand = "suggest" | "rename" | "chart-settings" | "select-charts" | "bulk-delete" | "delete";

/** A command picked from a panel's actions menu: which panel it is of (its store says which command). */
interface PanelCommandRequest {
    panel: string;
}

/** Every panel's actions menu, but for the panel itself: its commands a group at a time, and how its settings read. */
interface PanelMenu {
    groups: PanelMenuGroup[];
    sync_label: string;
    layouts: Record<string, string>;
    columns_label: string;
    min_columns: number;
    max_columns: number;
    step_icon: string;
}

/** Commands drawn together, between dividers, under a heading if they have one. */
interface PanelMenuGroup {
    heading: string | null;
    items: PanelMenuItem[];
}

/** A command in every panel's actions menu. */
interface PanelMenuItem {
    command: PanelCommand;
    label: string;
    icon: string;
    danger: boolean;
}

/** A panel's settings, as its actions menu shows and changes them. */
interface PanelSettings {
    sync: boolean;
    layout: "packed" | "grid" | "fill";
    grid_columns: number;
}

/** Panels that something is asked of together, by name. */
interface PanelsRequest {
    panels: string[];
}

/** What `parallel_coordinates_tooltip.js` says of the line under the cursor: whose it is, and its metric. */
interface ParallelCoordinatesHover {
    metric: string;
    offset: number;
    runs: LineRun[];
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

type Point = [number, number];

/** What a logged figure may load from other servers when it is drawn (#622): by default, nothing. */
interface RemoteResources {
    remote_resources: boolean;
    map_tiles: string | null;
}

/** What a series band's tooltip (`series_band_tooltip.js`) reads, from its figure's `layout.meta`. */
interface SeriesBandHover {
    title: string;
    offset: number;
    fill_opacity: number;
    quartiles_at_rest: boolean;
    counted: Counted;
    lines: BandLine[];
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
