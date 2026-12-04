// @ts-check
/**
 * @param {number} step The slider's.
 * @param {number | null} page The pager's.
 * @param {ImageSeriesData | null} data The chart's.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function imageSeriesScrub(step, page, data) {
    if (!data) {
        return window.dash_clientside.no_update;
    }
    // The slider's instance, which the chart's grid shares. Read from the inputs, not the trigger, because the initial call
    // has no trigger and still has to draw the first step.
    const instance = /** @type {InstanceId} */ (window.dash_clientside.callback_context.inputs_list[0].id)
        .instance;
    window.dlImageSeriesGrid.draw(instance, data, step, page);
    return String(step);
}
