// @ts-check
// Clientside body for `_runs_panel.py`'s fork follower: when an edit has branched the comparison on screen into one of the
// viewer's own (the page the browser holds is another's than the one shown), go to it. The address is the same page's with
// the new id and the rest of it as it was (what the viewer hid, which page of panels), so a link to a comparison stays a
// link to a comparison. Gone to as an in-app link is (`dlUrl.go`), which draws the page again as the copy.
// Returns `no_update` always -- side-effect only.
/**
 * @param {string | null} pageJson The page on screen, as the page store holds it.
 * @param {number | null | undefined} shownId The comparison the browser holds, if this is a comparison's page.
 * @returns {DashNoUpdate}
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function followFork(pageJson, shownId) {
    // Only a comparison page has a comparison to follow; the page store is on an experiment page too.
    const id = pageJson && shownId !== null ? JSON.parse(pageJson).id : shownId;
    if (shownId !== null && id !== shownId) {
        const url = new URL(window.location.href);
        url.pathname = url.pathname.replace(/(\/comparison\/)\d+/, `$1${id}`);
        window.dlUrl.go(url);
    }
    return window.dash_clientside.no_update;
}
