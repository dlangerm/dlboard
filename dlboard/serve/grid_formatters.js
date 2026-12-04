// @ts-check
// Value formatters for the ag-grid tables (the table chart, the file list, the Runs table), registered
// through dash-ag-grid's "functions as props" mechanism: a column def calls one as
// `{"function": "<name>(params)"}`, with the cell's params. Unlike a JS expression string,
// these need no `dangerously_allow_code`, and they run as ordinary JS rather than dash-ag-grid's parser.
window.dashAgGridFunctions = window.dashAgGridFunctions || {};

/**
 * A numeric cell: whole numbers as they are, otherwise three decimals from 1 up and four significant digits below it (so
 * a learning rate of 1e-4 is not `0.000`).
 * @param {AgGridValueParams<number | null | undefined>} params
 */
window.dashAgGridFunctions.dlboardNumber = (params) => {
    const value = params.value;
    if (value == null) {
        return "";
    }
    if (Number.isInteger(value)) {
        return value.toFixed(0);
    }
    return Math.abs(value) >= 1 ? value.toFixed(3) : Number(value.toPrecision(4)).toString();
};

/**
 * A file-list score: four significant digits.
 * @param {AgGridValueParams<number | string | null | undefined>} params
 */
window.dashAgGridFunctions.dlboardScore = (params) =>
    params.value == null ? "" : Number(params.value).toPrecision(4);

/**
 * The colours a run is pinned in, as the words a text filter matches (`red blue`): what a pin chip above a run list
 * filters by.
 * @param {AgGridValueParams<unknown, { _pins?: PinCell[] }>} params
 */
window.dashAgGridFunctions.dlboardPinColors = (params) =>
    (params.data?._pins ?? []).map((pin) => pin.color).join(" ");

/**
 * What a cell's tooltip says, shown only where the cell cut its text off (`tooltipShowMode: "whenTruncated"`): what the
 * cell shows, whole. A markdown link is its text; a cell that is not text (pins, a slider, a markdown picture such as a
 * table chart's thumbnail) has no tooltip.
 * @param {AgGridValueParams} params
 */
window.dashAgGridFunctions.dlboardCellTooltip = (params) => {
    const shown = params.valueFormatted ?? params.value;
    if (shown == null || typeof shown === "object" || /!\[[^\]]*\]\([^)]*\)/.test(String(shown))) {
        return undefined;
    }
    return String(shown).replace(/\[([^\]]*)\]\([^)]*\)/g, "$1");
};
