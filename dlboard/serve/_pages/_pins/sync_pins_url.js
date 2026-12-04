// Clientside body for `_pinned_runs.py`'s URL-sync callback: mirror the pinned-runs filters and page into the address bar
// (`dlUrl.write`), so the link can be shared (`PinFilter` reads them back). Only non-default state is written.
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function syncPinsUrl(colors, pinnedBy, experiment, search, page) {
    window.dlUrl.write({
        pins_color: colors?.join(","),
        pins_by: pinnedBy?.join(","),
        pins_exp: experiment,
        pins_q: search,
        pins_page: page > 1 ? String(page) : null,
    });
    return window.dash_clientside.no_update;
}
