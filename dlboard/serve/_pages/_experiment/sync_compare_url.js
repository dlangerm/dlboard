// Clientside body for `_run_compare.py`'s URL-sync callback: mirror the compare modal's state into the address bar
// (`dlUrl.write`), so the link can be shared (`CompareQuery` reads them back). Only non-default state is written
// (`compare_mode` when "all", `compare_page` past the first page), and every param goes away with the modal.
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function syncCompareUrl(opened, runs, mode, search, page) {
    const open = opened && runs?.length > 0;
    window.dlUrl.write({
        compare: open ? runs.join(",") : null,
        compare_mode: open && mode === "all" ? mode : null,
        compare_q: open ? search : null,
        compare_page: open && page > 1 ? String(page) : null,
    });
    return window.dash_clientside.no_update;
}
