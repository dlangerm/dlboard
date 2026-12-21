// Clientside body for a run list's Clear: deselect every row of the grid, which reports its selection as it always does (the
// bar then says nothing is selected). Returns `no_update` always -- side-effect only.
/**
 * @param {number | null | undefined} clicks
 * @param {string | null | undefined} gridId The list's grid, if it is drawn.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function clearRunListSelection(clicks, gridId) {
    if (clicks && gridId) {
        window.dash_ag_grid.getApi(gridId)?.deselectAll();
    }
    return window.dash_clientside.no_update;
}
