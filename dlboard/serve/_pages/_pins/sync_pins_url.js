// @ts-check
// Clientside body for `_pinned_runs.py`'s URL-sync callback: mirror the pinned-runs filters and page into the address bar
// (`dlUrl.write`), so the link can be shared. Bound to `params`, the param each `PinFilter` field is read back from.
// Only non-default state is written.
/**
 * @param {Record<"colors" | "pinned_by" | "experiment" | "q" | "page", string>} params `PinFilter.url_params()`.
 * @param {string[] | null | undefined} colors
 * @param {(string | number)[] | null | undefined} pinnedBy
 * @param {string | number | null | undefined} experiment
 * @param {string | null | undefined} search
 * @param {number | null | undefined} page
 * @returns {DashNoUpdate}
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function syncPinsUrl(params, colors, pinnedBy, experiment, search, page) {
    window.dlUrl.write({
        [params.colors]: colors?.join(","),
        [params.pinned_by]: pinnedBy?.join(","),
        [params.experiment]: experiment,
        [params.q]: search,
        [params.page]: page && page > 1 ? page : null,
    });
    return window.dash_clientside.no_update;
}
