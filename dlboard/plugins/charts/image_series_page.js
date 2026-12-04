// @ts-check
/**
 * @param {number} page The pager's page, from 1.
 * @param {{ page: number }[]} ids Each page's ids, from 0.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function imageSeriesPage(page, ids) {
    return ids.map((id) => (id.page === page - 1 ? {} : { display: "none" }));
}
