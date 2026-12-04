// @ts-check
// Clientside body for `_card_grid.py`'s URL-sync callback: mirror a project page grid's filter and page into the address
// bar (`dlUrl.write`), so a link shows the same cards. Bound to `params`, the param each `CardQuery` field of this grid
// is read back from (`CardGrid.url_params`). Only non-default state is written.
/**
 * @param {Record<"q" | "page", string>} params `CardGrid.url_params`.
 * @param {string | null | undefined} search
 * @param {number | null | undefined} page
 * @returns {DashNoUpdate}
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function syncCardsUrl(params, search, page) {
    window.dlUrl.write({
        [params.q]: search?.trim(),
        [params.page]: page && page > 1 ? page : null,
    });
    return window.dash_clientside.no_update;
}
