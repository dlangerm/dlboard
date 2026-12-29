/**
 * @param {unknown} _rowsChanged
 * @param {unknown} _cellEdited
 * @param {number | null | undefined} saves The save button's clicks.
 * @param {Record<string, string>[]} tables The form's grids, by id.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function chartParamTableValue(_rowsChanged, _cellEdited, saves, tables) {
    const { callback_context: context, no_update: noUpdate } = window.dash_clientside;
    // The table's rows as the mapping the setting holds: a row's key names its entry, and a cell left
    // blank is left out of it. Read from the grid itself, as `virtualRowData` doesn't follow a cell
    // being edited. `label` and `fixed` are the grid's own (how a row the chart supplies is shown and held in
    // place), not cells of the setting.
    const values = tables.map((table) => {
        // A pattern-matching id is the component's id string as JSON with its keys sorted.
        const api = /** @type {AgGridApi<ParamRow> | undefined} */ (
            window.dash_ag_grid.getApi(JSON.stringify(table, Object.keys(table).sort()))
        );
        if (!api) {
            return noUpdate;
        }
        /** @type {Record<string, Record<string, unknown>>} */
        const entries = {};
        api.forEachNode(({ data: { key, label: _label, fixed: _fixed, ...cells } }) => {
            if (key) {
                entries[key] = Object.fromEntries(
                    Object.entries(cells).filter(
                        ([, cell]) => cell !== null && cell !== undefined && cell !== "",
                    ),
                );
            }
        });
        return entries;
    });
    // Pressing save takes the focus from a cell being edited, which commits it, but the grid tells Dash so only after
    // the click. So the save is passed on from here, with the tables as they are now.
    const saved = context.triggered.some(({ prop_id }) => prop_id.endsWith(".n_clicks"));
    return [values, saved ? saves : noUpdate];
}
