// @ts-check
// The page's address, for the scripts that write it: served on every page (`app.py`), before any of them runs.
// The browser-side half of `_url.py`: a page's state is in its URL (`UrlState` reads it back), and these are the only two
// ways a script changes that URL.
window.dlUrl = {
    // Mirror `params` into the address bar: each one with a value is set, each `null`, `undefined` or `""` (its default)
    // removed, and every other param left alone. Nothing is drawn again: the page already shows this state.
    // By `replaceState`, so typing in a filter doesn't flood the back button; `push` makes the change a step back of its
    // own instead (an edit that branched into a new view). An address that doesn't change isn't written at all.
    write(params, { push = false } = {}) {
        const url = new URL(window.location.href);
        for (const [name, value] of Object.entries(params)) {
            if (value === null || value === undefined || value === "") {
                url.searchParams.delete(name);
            } else {
                url.searchParams.set(name, String(value));
            }
        }
        // Compared as params, not as text: a link may spell the same params another way (`%20` for `+`).
        if (url.searchParams.toString() === new URLSearchParams(window.location.search).toString()) {
            return;
        }
        if (push) {
            window.history.pushState({}, "", url);
        } else {
            window.history.replaceState({}, "", url);
        }
    },

    // Go to `address` the way an in-app link does: pushed onto the history and announced to Dash's page router, which
    // draws the page there (the router's own location does not follow the app's). Not a hard load: that would be undone
    // by the page's address bar mirror (`paging_side_effects.js`), which writes the address as the page last knew it.
    go(address) {
        window.history.pushState({}, "", address);
        window.dispatchEvent(new CustomEvent("_dashprivate_pushstate"));
    },
};
