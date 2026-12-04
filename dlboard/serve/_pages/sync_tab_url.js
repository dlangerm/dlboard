// @ts-check
// Clientside body for a page's tab URL-sync callback (the project page's, the admin page's): mirror the page's tab into
// the address bar as `?tab=` (`dlUrl.write`), so a link or a reload opens the page on it (the page's `layout()` reads it
// back). Returns `no_update` always -- side-effect only.
/**
 * @param {string | null | undefined} tab
 * @returns {DashNoUpdate}
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function syncTabUrl(tab) {
    if (tab) {
        window.dlUrl.write({ tab });
    }
    return window.dash_clientside.no_update;
}
