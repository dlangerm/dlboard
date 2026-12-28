/**
 * Clientside body for `_panel_selection.py`'s callback: once the page is edited, only panels still on it are selected
 * (`panel_selection.js`).
 * @param {string | null | undefined} pageJson The page the browser holds, as JSON.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function keepPanelSelection(pageJson) {
    if (pageJson) {
        /** @type {{ panels: { name: string }[] }} */
        const page = JSON.parse(pageJson);
        window.dlPanelSelection.keep(page.panels.map((panel) => panel.name));
    }
    return window.dash_clientside.no_update;
}
