// What a page's scripts find on `window`, for `tsc` to check the scripts that opt in (`// @ts-check`) against. Only a
// type, outside the package: nothing here is served or shipped. A script that puts something on `window` for others says
// what it is here. React and ReactDOM are typed by their own `@types` (the `tsc` hook installs them).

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

interface Window {
    /** Dash's own: what a clientside callback's body reads. */
    dash_clientside: {
        no_update: DashNoUpdate;
        set_props(id: string, props: Record<string, unknown>): void;
        callback_context: { triggered: { prop_id: string; value: unknown }[] };
    };

    /** dash-ag-grid's: the functions a column def names, by name, each saying what cell it takes. */
    dashAgGridFunctions: Record<string, (params: AgGridValueParams<never, never>) => unknown>;

    /** dash-ag-grid's: the cell components a column def names, by name. */
    dashAgGridComponentFunctions: Record<string, unknown>;

    /** dash-mantine-components': the functions a prop names (`{"function": "<name>"}`), by name. */
    dashMantineFunctions: Record<string, unknown>;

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
