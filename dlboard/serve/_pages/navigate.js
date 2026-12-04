// @ts-check
// Clientside body for `register_navigate`: go to the address a server callback stored, the way an in-app link does
// (`dlUrl.go`). Returns `no_update` always -- side-effect only; the empty store a page is drawn with goes nowhere.
/**
 * @param {string | null | undefined} destination
 * @returns {DashNoUpdate}
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function navigate(destination) {
    if (destination) {
        window.dlUrl.go(destination);
    }
    return window.dash_clientside.no_update;
}
