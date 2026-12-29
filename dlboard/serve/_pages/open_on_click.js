/**
 * @param {boolean} opened What a click makes of the dialog.
 * @param {number | null | undefined} nClicks
 * @returns {boolean | DashNoUpdate}
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function openOnClick(opened, nClicks) {
    return nClicks ? opened : window.dash_clientside.no_update;
}
