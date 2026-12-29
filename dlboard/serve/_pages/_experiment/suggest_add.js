/**
 * @param {number} limit The most suggestions added at once with none ticked.
 * @param {unknown[] | null | undefined} selected The suggestions ticked.
 * @param {number | null | undefined} matching How many suggestions the filter leaves.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function suggestAdd(limit, selected, matching) {
    // What the drawer's button says it adds, and whether it is disabled: here, as it changes on every tick.
    if (selected?.length) {
        return [`Add selected (${selected.length})`, false];
    }
    const all = matching ?? 0;
    return [all > limit ? `Add ${limit} of ${all}` : `Add all ${all}`, all === 0];
}
