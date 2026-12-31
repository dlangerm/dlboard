/**
 * Clientside body for `_page_selection.py`'s callback: selects the charts a panel's "Select all charts" found
 * (`page_selection.js`).
 * @param {ChartsRequest | null | undefined} found
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function selectCharts(found) {
    if (found) {
        window.dlPageSelection.charts.add(found.charts);
    }
    return window.dash_clientside.no_update;
}
