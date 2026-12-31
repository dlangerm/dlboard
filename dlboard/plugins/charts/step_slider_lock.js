// Moves every other step slider of a synced panel along with the one dragged, whatever chart each is of (`_step_slider.py`).
/**
 * @param {number[]} values Each slider's.
 * @param {Record<string, string>[]} ids Each slider's.
 * @param {{ value: number }[][]} marks Each slider's steps.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function stepSliderLock(values, ids, marks) {
    // A pattern-matching id is the element's DOM id as JSON with its keys sorted.
    /** @param {Record<string, unknown>} id */
    const domId = (id) => JSON.stringify(id, Object.keys(id).sort());
    // The slider values this script set itself, by slider: their own change events are not the
    // user's, and passing them on would bounce them back and forth between sliders whose steps differ.
    // On `window` because Dash takes this file as one function expression, with nothing outside it.
    window.dlStepSliderLockedTo ??= {};
    const lockedTo = window.dlStepSliderLockedTo;
    const noUpdate = window.dash_clientside.no_update;
    // Dash makes one call for all that changed since the last: a slider moved again before the ones that
    // followed it are heard comes with them, in any order, so `triggered_id` (the first) may be a follower.
    const changed = new Set(window.dash_clientside.callback_context.triggered.map(({ prop_id }) => prop_id));
    let draggedIndex = -1;
    ids.forEach((id, i) => {
        const slider = domId(id);
        if (!changed.has(`${slider}.value`)) {
            return;
        }
        if (draggedIndex < 0 && lockedTo[slider] !== values[i]) {
            draggedIndex = i;
        }
        // Heard now, whatever it says: a note kept would have a later move to that step ignored.
        delete lockedTo[slider];
    });
    if (draggedIndex < 0) {
        return noUpdate;
    }
    /** @param {Record<string, unknown>} id */
    const element = (id) => document.getElementById(domId(id));
    // The panel sets this on its charts' container when its "sync" setting is on.
    const panel = element(ids[draggedIndex])?.closest("[data-dl-panel-sync]");
    if (!panel) {
        return noUpdate;
    }
    ids.forEach((id, i) => {
        if (i === draggedIndex || !panel.contains(element(id))) {
            return;
        }
        // The latest step this slider has at or before the dragged one, like a chart does for a run
        // that has not logged at that step: the first one if it has none yet.
        const steps = marks[i].map((mark) => mark.value).sort((a, b) => a - b);
        const target = steps.filter((step) => step <= values[draggedIndex]).pop() ?? steps[0];
        if (target !== values[i]) {
            lockedTo[domId(id)] = target;
            window.dash_clientside.set_props(id, { value: target });
        }
    });
    return noUpdate;
}
