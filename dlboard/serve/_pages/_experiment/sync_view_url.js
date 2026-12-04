// @ts-check
// Clientside body for `_views.py`'s URL-sync callback: whenever `STATE_VIEW_ID` changes because an edit branched into a
// new personal view (`sync_view_after_edit`, off the back of `_page_repository.py`'s `save_page`), reflect that in the
// address bar as a step back of its own (`dlUrl.write`'s `push`) -- not a navigation the way `view_navigate.js` does for
// an explicit picker switch: the edit that caused this already drew everything there is to see.
// Declares `STATE_VIEW_ID` as both Input and Output (always returning `no_update`) purely to piggyback on its changes --
// there's no Dash prop that means "the browser's own URL".
/**
 * @param {number | null | undefined} viewId The view on screen; none for the shared one.
 * @returns {DashNoUpdate}
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function syncViewUrl(viewId) {
    window.dlUrl.write({ view: viewId }, { push: true });
    return window.dash_clientside.no_update;
}
