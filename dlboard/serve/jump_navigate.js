// @ts-check
// Clientside body for `_jump.py`'s navigation callback: go to the picked path the way an in-app link does (`dlUrl.go`),
// close the palette, and clear the pick so the same destination can be chosen again next time.
/**
 * @param {string | null | undefined} path
 * @returns {DashNoUpdate | [false, null]} The palette closed and its pick cleared, once there is a pick.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function jumpNavigate(path) {
    if (!path) {
        return window.dash_clientside.no_update;
    }
    if (path !== window.location.pathname) {
        window.dlUrl.go(path);
    }
    return [false, null];
}
