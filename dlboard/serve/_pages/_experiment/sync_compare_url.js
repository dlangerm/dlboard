// @ts-check
// Clientside body for `_run_compare.py`'s URL-sync callback: mirror the compare modal's state into the address bar
// (`dlUrl.write`), so the link can be shared. Bound to `params`, the param each `CompareQuery` field is read back from.
// Only non-default state is written (the mode when "all", the page past the first), and every param goes away with the
// modal.
/**
 * @param {Record<"runs" | "mode" | "search" | "page", string>} params `CompareQuery.url_params()`.
 * @param {boolean | null | undefined} opened
 * @param {(string | number)[] | null | undefined} runs
 * @param {"diff" | "all" | null | undefined} mode A `CompareMode`.
 * @param {string | null | undefined} search
 * @param {number | null | undefined} page
 * @returns {DashNoUpdate}
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function syncCompareUrl(params, opened, runs, mode, search, page) {
    const open = opened && runs && runs.length > 0;
    window.dlUrl.write({
        [params.runs]: open ? runs.join(",") : null,
        [params.mode]: open && mode === "all" ? mode : null,
        [params.search]: open ? search : null,
        [params.page]: open && page && page > 1 ? page : null,
    });
    return window.dash_clientside.no_update;
}
