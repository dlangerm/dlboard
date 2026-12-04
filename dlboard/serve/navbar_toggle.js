// @ts-check
// Clientside body for `app.py`'s navbar-toggle callback: flips the persisted collapsed state.
/**
 * @param {number | null | undefined} nClicks
 * @param {boolean | null | undefined} collapsed
 * @returns {boolean | DashNoUpdate}
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function navbarToggle(nClicks, collapsed) {
    return nClicks ? !collapsed : window.dash_clientside.no_update;
}
