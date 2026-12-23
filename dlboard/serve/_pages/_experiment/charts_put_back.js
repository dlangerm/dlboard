// Puts the charts the page has kept back in their places (`dlKeptCharts` in `charts_in_view.js`, which asks for it). A
// callback, not `set_props`: Dash never starts the callbacks of what that puts on the page, a chart's own among them.
/**
 * @param {number} _asked How often it has been asked for: which places are to be filled, `take` says.
 * @param {Record<string, unknown>[]} places The id of each place still waiting for its chart.
 * @returns {unknown[]} What goes in each: nothing new, unless a chart is to be put back there.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function chartsPutBack(_asked, places) {
    return places.map(
        (place) =>
            window.dlKeptCharts.take(window.dash_component_api.stringifyId(place)) ??
            window.dash_clientside.no_update,
    );
}
