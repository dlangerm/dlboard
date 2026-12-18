// Clientside body for `app.py`'s navbar-state callback: applies the persisted collapsed/width state
// (from localStorage) and hides the navbar -- and its toggle -- entirely on pages that have nothing
// to put in it (home, admin: anything outside a project). Decided from the URL alone, so it runs in
// the browser as the page mounts rather than waiting on a server round trip.
// Width bounds are `app.py`'s `_NAVBAR_WIDTH`, which `navbar_resize.js` is served with as `window.dlNavbarWidth`.
/**
 * @param {string | null | undefined} pathname
 * @param {boolean | null | undefined} collapsed
 * @param {number | null | undefined} width
 * @returns {[{ width: number, breakpoint: string, collapsed: { mobile: boolean, desktop: boolean } }, { display?: string }]}
 *     The AppShell's `navbar` prop, and the toggle's style.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function navbarState(pathname, collapsed, width) {
    const bounds = window.dlNavbarWidth;
    const hasContent = /^\/(project|experiment|comparison)\//.test(pathname || "");
    const hidden = !hasContent || Boolean(collapsed);
    return [
        {
            width: width
                ? Math.floor(Math.max(bounds.min, Math.min(window.innerWidth * bounds.max_share, width)))
                : bounds.default,
            breakpoint: "sm",
            collapsed: { mobile: hidden, desktop: hidden },
        },
        hasContent ? {} : { display: "none" },
    ];
}
