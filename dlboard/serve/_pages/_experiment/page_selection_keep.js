/**
 * Clientside body for `_page_selection.py`'s callback: once the page is edited, only what is still on it is selected
 * (`page_selection.js`).
 * @param {string | null | undefined} pageJson The page the browser holds, as JSON.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function keepPageSelection(pageJson) {
    if (pageJson) {
        /** @type {{ panels: { name: string, charts: { id: string }[] }[] }} */
        const page = JSON.parse(pageJson);
        window.dlPageSelection.panels.keep(page.panels.map((panel) => panel.name));
        window.dlPageSelection.charts.keep(
            page.panels.flatMap((panel) => panel.charts.map((chart) => chart.id)),
        );
    }
    return window.dash_clientside.no_update;
}
