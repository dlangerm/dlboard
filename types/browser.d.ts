// What a page's scripts find on `window`, for `tsc` to check every script against. Only a type, outside the package:
// nothing here is served or shipped. A script that puts something on `window` for others says what it is here. React
// and ReactDOM are typed by their own `@types` (the `tsc` hook installs them). What the server sends a script is in
// `models.d.ts`, generated from the models that send it.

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
    deselectAll(): void;
    forEachNode(visit: (node: AgGridRowNode<D>) => void): void;
    forEachNodeAfterFilter(visit: (node: AgGridRowNode<D>) => void): void;
    addEventListener(event: string, listener: () => void): void;
    removeEventListener(event: string, listener: () => void): void;
    isDestroyed(): boolean;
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
    dlImageSeriesGrid: {
        draw(instance: string, data: ImageSeriesData, step: number, page: number | null): void;
    };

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

    /** Every chart's tooltip card, for a chart that draws its own (`plugins/charts/_chart_tooltip.js`). */
    dlChartTooltip: {
        element(tag: string, className: string, ...children: (Node | string)[]): HTMLElement;
        format(value: number): string;
        place(card: HTMLElement, x: number, y: number, offset: number): void;
        swatch(color: string, dash?: string): SVGSVGElement;
    };

    /** A series band's tooltip (`plugins/charts/series_band_tooltip.js`): what it says with the cursor at step `x`, value `y`. */
    dlSeriesBand: {
        card(hover: SeriesBandHover, said: BandReadout): HTMLElement;
        readout(hover: SeriesBandHover, x: number, y: number): BandReadout;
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
    Plotly?: {
        react(graph: Element, figure: PlotlyFigure): unknown;
        restyle(graph: Element, update: Record<string, unknown[]>): unknown;
    };

    React: typeof React;

    /** The mask defaults of `overlay.py`, served ahead of `plugins/charts/_layered_picture.js`. */
    dlMaskDefaults: { DEFAULT_CLASS_COLORS: string[]; DEFAULT_MASK_OPACITY: number };

    /** The downloads of pictures and their layers, a few at a time (`plugins/charts/_picture_loads.js`). */
    dlPictureLoads: {
        queue(element: Element, frame: Element, load: () => Promise<unknown>): void;
        forget(element: Element): void;
    };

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

    /** Which panels are selected, by name, and which charts, by id (`_experiment/page_selection.js`). */
    dlPageSelection: { panels: PageSelection; charts: PageSelection };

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

    /** Dash's own: what is on the page. */
    dash_component_api: {
        /** The component `id` names (a pattern-matched one by its id), with its class (`type`) and its props as they are now, if it is on the page. */
        getLayout(
            id: string | Record<string, unknown>,
        ): { type: string; props: Record<string, unknown> } | undefined;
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

    /** How wide the navbar may be (`max_share` a share of the window, the rest pixels): `app.py`'s `_NAVBAR_WIDTH`, served ahead of `navbar_resize.js`. */
    dlNavbarWidth: { min: number; max_share: number; default: number };
}

/** What is selected of one kind, each by its name or id (`_experiment/page_selection.js`). */
interface PageSelection {
    /** What a drag of `name` takes: every selected one if it is one of them, itself first. */
    dragged(name: string): string[];
    /** Select `names` too. */
    add(names: string[]): void;
    /** Deselect all but `names`, those there now, and show the rest as selected. */
    keep(names: string[]): void;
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

/** A Plotly figure, as a chart sends it. */
interface PlotlyFigure {
    data: unknown;
    layout: unknown;
    frames?: unknown;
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

/** A shape of an overlay, as its file holds it (`models.d.ts`). */
type OverlayShape = Overlay["shapes"][number];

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
