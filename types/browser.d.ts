// What a page's scripts find on `window`, for `tsc` to check every script against. Only a type, outside the package:
// nothing here is served or shipped. A script that puts something on `window` for others says what it is here. React
// and ReactDOM are typed by their own `@types` (the `tsc` hook installs them).

/** What a clientside callback returns for an output it leaves as it is. */
interface DashNoUpdate {
    readonly __brand: "DashNoUpdate";
}

/** A query param's value as a script writes it: `null`, `undefined` or `""` means none (its default). */
type UrlParamValue = string | number | null | undefined;

/** What dash-ag-grid hands a value function a column def names (`{"function": "<name>(params)"}`). */
interface AgGridValueParams<V = unknown, D = Record<string, unknown>> {
    value: V;
    valueFormatted?: string | null;
    data?: D;
}

/** What dash-ag-grid hands a cell component, besides the `cellRendererParams` / `cellEditorParams` of its column def. */
interface AgGridCellProps<V = unknown, D = Record<string, unknown>> {
    value: V;
    data: D;
    node: { setDataValue(colId: string, value: unknown): void };
    column: { getColId(): string };
    /** Reported by the grid as `cellRendererData`, for the page to act on. */
    setData(data: unknown): void;
}

/** A colour a run is pinned in, as a run list's row carries it (`_pages/_pins/`). */
interface PinCell {
    color: string;
    css: string;
    who: string[];
    mine: boolean;
}

/** A run list's row, as the grid holds it (`_pages/_run_list/`): its fields, and what its cells draw from. */
interface RunRow {
    run_id: number;
    _pins?: PinCell[];
    [field: string]: unknown;
}

/** A grid's row, as ag-grid hands it over. */
interface AgGridRowNode<D = RunRow> {
    data: D;
    rowIndex: number | null;
    setDataValue(field: string, value: unknown): void;
    setSelected(selected: boolean): void;
}

/** The part of ag-grid's grid API the page's scripts use. */
interface AgGridApi<D = RunRow> {
    getFilterModel(): Record<string, unknown>;
    setFilterModel(model: Record<string, unknown>): void;
    setGridOption(option: "rowData", value: D[]): void;
    refreshCells(params: { force?: boolean; rowNodes?: AgGridRowNode<D>[] }): void;
    getRowNode(id: string): AgGridRowNode<D> | undefined;
    getColumn(field: string): unknown;
    onFilterChanged(): void;
    getSelectedRows(): D[];
    getSelectedNodes(): AgGridRowNode<D>[];
    forEachNode(visit: (node: AgGridRowNode<D>) => void): void;
    applyTransaction(transaction: { add: Partial<D>[] }): { add: AgGridRowNode<D>[] };
    startEditingCell(params: { rowIndex: number; colKey: string }): void;
}

/**
 * The pattern-matched id of a chart's component, as `callback_context.inputs_list` gives it: `instance` is the chart it
 * belongs to, which `dlPictureViewer` and `dlImageSeriesGrid` keep their state by. Cast to, not checked.
 */
interface InstanceId {
    type: string;
    instance: string;
}

interface Window {
    /** dash-ag-grid's: a grid's API, by the grid's id (`getApiAsync` waits for the grid to be ready). */
    dash_ag_grid: {
        getApi<D = RunRow>(id: string): AgGridApi<D> | undefined;
        getApiAsync<D = RunRow>(id: string): Promise<AgGridApi<D>>;
    };

    /** The enlarged view of a picture (`plugins/charts/_picture_viewer.js`), by the chart instance it is of. */
    dlPictureViewer: {
        open(instance: string, data: ImageSeriesData, run: string, step: number | null): void;
        show(instance: string, picture: ViewedPicture): void;
        close(instance: string): void;
        drawLayers(instance: string, src: string, layers: DrawnLayer[]): void;
        /** The step `run` shows when the slider is at `step`: the latest it has at or before it, else its first. */
        stepOf(data: ImageSeriesData, run: string, step: number): number;
    };

    /** An image chart's thumbnails (`plugins/charts/image_series_grid.js`). */
    dlImageSeriesGrid: { draw(instance: string, data: ImageSeriesData, step: number, page: number | null): void };

    /** A Plotly chart's figures (`plugins/charts/plotly_chart.js`), made by its first call. */
    dlPlotlyChart?: {
        figureFor(id: { run: string }, payload: PlotlyChartData, step: number): Promise<unknown>;
        prefetch(payload: PlotlyChartData, step: number): void;
    };

    /** A console chart's reading and drawing (`plugins/charts/console.js`), made by its first call. */
    dlConsole?: {
        text(url: string): Promise<string>;
        settled(raw: string): string;
        plain(line: string): string;
        entries(tags: ConsoleShown["tags"], lines: string[]): ConsoleEntry[];
        position(shown: ConsoleShown): string;
        show(root: HTMLElement, entries: ConsoleEntry[], url?: string, atEnd?: boolean): void;
    };

    /** The page's theme colours for a Plotly figure that names them as CSS variables (`plugins/charts/plotly_colors.js`). */
    dlPlotlyColors: { resolveColor(text: string): string; resolve<T>(node: T, key?: string): T };

    /** Each themed chart's figure as the server sent it, by its graph's DOM id (`plugins/charts/themed_figure.js`). */
    dlThemedFigures?: { figures: Map<string, PlotlyFigure> };

    /** The value a step slider was set to by its panel's lock, by its DOM id (`plugins/charts/step_slider_lock.js`). */
    dlStepSliderLockedTo?: Record<string, number>;

    /** The table charts' grids mounting, by their saved page's key (`plugins/charts/table_chart_page.js`). */
    dlTablesMounting?: Set<string>;

    /** Plotly's, where a chart has loaded it. */
    Plotly?: { react(graph: Element, data: unknown, layout: unknown): unknown };

    React: typeof React;

    /** The mask defaults of `overlay.py`, served ahead of `plugins/charts/_layered_picture.js`. */
    dlMaskDefaults: { DEFAULT_CLASS_COLORS: string[]; DEFAULT_MASK_OPACITY: number };

    /** Draws the layers over a picture (`plugins/charts/_layered_picture.js`). */
    dlLayeredPicture: {
        show(
            layer: HTMLElement,
            picture: HTMLImageElement,
            pictureUrl: string,
            layers: DrawnLayer[],
            styleOf: (name: string) => LayerStyle,
        ): void;
        applyStyle(holder: HTMLElement, style: LayerStyle): void;
    };

    /** A picture's layers with their legend (`plugins/charts/_layer_legend.js`). */
    dlLayerLegend: {
        show(layer: HTMLElement, picture: HTMLImageElement, pictureUrl: string, layers: DrawnLayer[]): void;
        restyle(instance: string): void;
    };

    /** What a viewer has changed in a chart, and how they look at it, kept for this tab (`_experiment/chart_view_state.js`). */
    dlChartViewState: ChartViewState;

    /** The page of panels and charts shown last (`_experiment/paging_side_effects.js`). */
    dlboardLastPaging?: Paging | null;

    /** Says what the Unpin menu offers, for the selected rows (`_pages/_pins/unpin_colors.js`). */
    dlSetUnpinColors?: (selectedRows: RunRow[] | { ids?: unknown[] } | null | undefined) => void;

    /** Each grid's row updates, applied in the order they came (`_pages/_run_list/apply_row_updates.js`). */
    dlRowUpdateQueues?: Record<string, Promise<void>>;

    /** Dash's own: what a clientside callback's body reads. */
    dash_clientside: {
        no_update: DashNoUpdate;
        /** Set `props` of the component `id` names (a pattern-matched one by its id). */
        set_props(id: string | Record<string, unknown>, props: Record<string, unknown>): void;
        callback_context: {
            triggered: { prop_id: string; value: unknown }[];
            /** The id of what fired, parsed if it is pattern-matched. */
            triggered_id?: unknown;
            /** Each input, in order: its id (parsed if pattern-matched), and a list of them for an `ALL` one. */
            inputs_list: { id: unknown; property: string; value?: unknown }[];
            /** The output, or each of them, as `inputs_list` says an input. */
            outputs_list: { id: unknown; property: string };
        };
    };

    /** dash-ag-grid's: the functions a column def names, by name, each saying what cell it takes. */
    dashAgGridFunctions: Record<string, (params: AgGridValueParams<never, never>) => unknown>;

    /** dash-ag-grid's: the cell components a column def names, by name. */
    dashAgGridComponentFunctions: Record<string, unknown>;

    /** dash-mantine-components': the functions a prop names (`{"function": "<name>"}`), by name. */
    dashMantineFunctions: Record<string, unknown>;

    /** What a page's scripts ask of its elements (`serve/dom.js`). */
    dlDom: {
        /** The element `target` is, or is in, that `selector` matches: none for a target that is not an element. */
        closest(target: EventTarget | null | undefined, selector: string): HTMLElement | null;
    };

    /** How a page's scripts write its address (`serve/url.js`). */
    dlUrl: {
        /**
         * Mirror `params` into the address: each with a value set, each without one removed, every other left alone.
         * By `replaceState`, unless `push` makes the change a step back of its own.
         */
        write(params: Record<string, UrlParamValue>, options?: { push?: boolean }): void;
        /** Go to `address` the way an in-app link does. */
        go(address: string | URL): void;
    };

    /** How wide the navbar may be, in pixels: `app.py`'s `_NAVBAR_WIDTH`, served ahead of `navbar_resize.js`. */
    dlNavbarWidth: { min: number; max: number; default: number };
}

/** Which page of panels, and of each panel's charts, is shown (`_experiment/_paging.py`'s `Paging`, as JSON). */
interface Paging {
    query: Record<string, UrlParamValue>;
    panel_page: number;
    charts: Record<string, { page: number }>;
}

/** A chart's viewer state, by its card's `data-dl-view-key` (`_experiment/chart_view_state.js`). */
interface ChartViewState {
    /** What the viewer changed, or `null` for nothing. */
    read(key: string): unknown;
    write(key: string, state: unknown): void;
    /** Forget what was changed, and tell the chart (by `event`) to draw what it has saved. */
    clear(key: string): void;
    /** Show the cards of `key` as changed, or not. */
    mark(key: string): void;
    /** How the viewer looks at the chart: never saved. */
    local(key: string): Record<string, unknown>;
    setLocal(key: string, change: Record<string, unknown>): void;
    event: string;
}

/** A row of a chart setting's table (`_experiment/_chart_settings_form.py`): its key, its cells, and how a row the chart supplies is shown and held. */
interface ParamRow {
    key?: string;
    label?: string;
    fixed?: boolean;
    [cell: string]: unknown;
}

/** What an image chart sends the browser (`plugins/charts/image_series.py`): each run's picture at each step, and what is drawn over it. */
interface ImageSeriesData {
    /** By run, then by step (as text): its picture's URL, the caption of its tags, and its tags by name. */
    per_run_urls: Record<string, Record<string, string>>;
    per_run_captions: Record<string, Record<string, string>>;
    per_run_tags: Record<string, Record<string, Record<string, string>>>;
    /** What is drawn over each picture, by the picture's URL. */
    overlays: Record<string, DrawnLayer[]>;
    /** Every step each run logged the picture's key at, in order. */
    per_run_steps: Record<string, number[]>;
    per_run_names: Record<string, string>;
    /** The classes that mark a run in its color and dash (`series_swatch_class`). */
    per_run_swatches: Record<string, string>;
    /** The name of the slider's axis. */
    x_axis: string;
    grid: ImageGridLayout;
}

/** How an image chart's thumbnails are laid out (`_GridLayout` in `plugins/charts/image_series.py`). */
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

/** A picture a table chart's cell links to (`_ArtifactLink` in `plugins/charts/table_chart.py`). */
interface ViewedPicture {
    href: string;
    /** The layers logged beside it at the same step, bottom first. */
    layers: DrawnLayer[];
    /** The key it was logged under, as its column is titled. */
    title: string;
    run: string;
    /** The run's color, as the class its name is marked with. */
    swatch: string;
    step: number | null;
    tags: Record<string, string>;
}

/** A Plotly figure, as a chart sends it. */
interface PlotlyFigure {
    data: unknown;
    layout: unknown;
}

/** A layer to draw over one picture (`DrawnLayer` in `plugins/charts/_layers.py`). */
interface DrawnLayer {
    url: string;
    /** `LayerKind`: an overlay of shapes, or a picture. */
    kind: string;
    /** Its artifact key, which its style is looked up by. */
    layer: string;
}

/** How a layer is drawn: shown or not, and at what opacity. */
interface LayerStyle {
    hidden: boolean;
    opacity: number;
}

/** A class of a mask, or a labelled shape, as a layer's legend lists it. */
interface LayerClass {
    label: string;
    color: string;
}

/** A shape of an overlay (`dlboard.client.artifacts.overlay`), its coordinates fractions of the picture's size. */
type OverlayShape =
    | { kind: "box"; x: number; y: number; width: number; height: number; label?: string | null; color: string }
    | { kind: "polyline" | "polygon"; points: [number, number][]; label?: string | null; color: string }
    | OverlayMask;

/** A mask (`ImageMask`): runs of `N, I` pairs, `N` pixels of class `I`, over its `shape` (`[height, width]`). */
interface OverlayMask {
    kind: "mask";
    shape: [number, number];
    data: number[];
    colors?: Record<number, string> | null;
    classnames?: Record<number, string> | null;
    opacity?: number;
    label?: undefined;
    color?: undefined;
}

/** An overlay's file, as it is fetched. */
interface Overlay {
    shapes: OverlayShape[];
}

/** What the layer scripts keep on the elements they draw. */
interface HTMLElement {
    /** A layer's holder: what it holds, once drawn (`_layered_picture.js`). */
    dlClasses?: LayerClass[];
    /** A layer's holder: draws it, the first time it is shown. */
    dlDraw?: (() => void) | null;
}

interface SVGElement {
    /** A mask's picture, freed when its layer is drawn again (`_layered_picture.js`). */
    dlObjectUrl?: string;
}

/** The chunk a console chart shows (`Shown` in `plugins/charts/console.py`). */
interface ConsoleShown {
    url: string;
    step: number;
    first_step: number;
    last_step: number;
    /** What the client said of the chunk: output dropped before it, the run's cap reached. */
    tags?: { dropped_chars?: number; capped?: boolean; [tag: string]: unknown };
    way?: "oldest" | "older" | "newer" | "newest" | null;
}

/** How a console entry is drawn: its runs of text, each in one style, and how many characters wide it is. */
interface ConsoleEntryView {
    className: string;
    title?: string;
    runs: { chars: string[]; make: (part: string) => Node }[];
    width?: number;
}

/** An entry of a console chart's list: a line of the chunk, or a notice about it (output dropped, the cap reached). */
interface ConsoleEntry {
    line?: string;
    notice?: string;
    view?: ConsoleEntryView;
}

/** What a Plotly chart draws from (`_Figures` in `plugins/charts/plotly_chart.py`). */
interface PlotlyChartData {
    /** What a figure may load from other servers (`RemoteResources`). */
    remote: { remote_resources: boolean; map_tiles: string | null };
    runs: Record<string, PlotlyRunFigures>;
    order: number[];
    steps: number[];
    theme: Record<string, unknown> | null;
    keep_view: boolean;
    template?: string | null;
    data_steps?: "accumulate" | "latest" | "scrub" | null;
    thinned?: number;
}

/** One run's figures (`_RunFigures`): by step, its figure, or for a template the data it logged; and the metrics bound. */
interface PlotlyRunFigures {
    name: string;
    swatch: string;
    color: string;
    dash: string;
    urls: Record<string, string>;
    metric_steps: number[];
    metrics?: Record<string, (number | null)[]>;
}
