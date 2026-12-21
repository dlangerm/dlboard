// Clientside body for a run list's action bar: shown once a row is selected, over the list's header row, saying how many are (the
// bar says "selected" after the number where there is room). The table is seeded with
// its selection as `{ids: [...]}` until ag-grid reports the rows themselves, so both shapes are counted. The Pin menu of the
// bar is told what the selected rows hold (`unpin_colors.js`).
/** @param {RunRow[] | { ids?: unknown[] } | null | undefined} selectedRows */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function runListSelection(selectedRows) {
    const count = Array.isArray(selectedRows) ? selectedRows.length : (selectedRows?.ids || []).length;
    window.dlSetUnpinColors?.(selectedRows);
    return [{ display: count ? "flex" : "none" }, String(count)];
}
