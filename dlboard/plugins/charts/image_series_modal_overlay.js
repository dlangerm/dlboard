// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function imageSeriesModalOverlay(src, data) {
    // The enlarged view's picture is now `src`: its layers are drawn over it. The layer's own style is never changed here: the
    // drawing is a side effect.
    if (src) {
        const instance = window.dash_clientside.callback_context.inputs_list[0].id.instance;
        window.dlPictureViewer.drawLayers(instance, src, data.overlays?.[src] ?? []);
    }
    return window.dash_clientside.no_update;
}
