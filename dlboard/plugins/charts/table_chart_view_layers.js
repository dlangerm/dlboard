// @ts-check
/**
 * @param {string | null | undefined} src The picture the enlarged view now shows.
 * @param {ViewedPicture | null | undefined} picture The picture clicked.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function tableChartViewLayers(src, picture) {
    // The enlarged view's picture is now `src`: the layers of the picture clicked are drawn over it. The layer's own style is
    // never changed here: the drawing is a side effect.
    if (src && picture?.href === src) {
        const instance = /** @type {InstanceId} */ (window.dash_clientside.callback_context.inputs_list[0].id)
            .instance;
        window.dlPictureViewer.drawLayers(instance, src, picture.layers);
    }
    return window.dash_clientside.no_update;
}
