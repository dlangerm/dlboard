// @ts-check
// Clientside body for a run list's column picker (`_columns_picker.py`): its Apply button is shown only while the columns
// picked differ from those applied, in any order.
/**
 * @param {string[] | null | undefined} value The columns picked.
 * @param {string[] | null | undefined} applied The columns the list shows.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function hparamColsChanged(value, applied) {
    const a = [...(value || [])].sort();
    const b = [...(applied || [])].sort();
    const changed = a.length !== b.length || a.some((v, i) => v !== b[i]);
    return changed ? { flexShrink: 0 } : { display: "none", flexShrink: 0 };
}
