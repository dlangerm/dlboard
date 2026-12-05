// Clientside body for `_card_grid.py`'s URL-sync callback: mirror a project page grid's filter and page into the address
// bar (`dlUrl.write`), so a link shows the same cards (`CardQuery.of` reads them back). The grid is named by its filter's
// id (`<grid>-filter`), and its parameters are `<grid>_q` and `<grid>_page`. Only non-default state is written.
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function syncCardsUrl(search, page, filterId) {
    const grid = String(filterId).replace(/-filter$/, "");
    window.dlUrl.write({
        [`${grid}_q`]: search?.trim(),
        [`${grid}_page`]: page > 1 ? String(page) : null,
    });
    return window.dash_clientside.no_update;
}
