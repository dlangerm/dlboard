/**
 * @param {number} pauseMs How long typing has to pause.
 * @param {unknown[]} _inputs What is listened to: any component, typed in or not.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
async function onceTypingPauses(pauseMs, ..._inputs) {
    // Dash drops the answer of a call once a newer one is made, so of the keys typed only the last one's is heard.
    // Any other change (a choice, a switch, several inputs at once as a form is built) is answered at once.
    const { triggered, triggered_id } = window.dash_clientside.callback_context;
    const changed = /** @type {string | Record<string, unknown>} */ (triggered_id);
    const typedIn =
        triggered.length === 1 &&
        ["NumberInput", "TextInput"].includes(window.dash_component_api.getLayout(changed)?.type ?? "");
    if (typedIn) {
        await new Promise((resolve) => setTimeout(resolve, pauseMs));
    }
    return Date.now();
}
