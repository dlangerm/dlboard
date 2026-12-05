// @ts-check
/**
 * @param {boolean} opened Whether the enlarged view is open.
 * @param {ViewedPicture | null | undefined} picture The picture clicked.
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function tableChartViewPicture(opened, picture) {
    // The enlarged view of a table chart shows the picture whose thumbnail was clicked (`table_chart_cells.js`), while it is
    // open. It sets the picture's `src` itself, from the browser, once the picture has loaded (`_picture_viewer.js`).
    const instance = /** @type {InstanceId} */ (window.dash_clientside.callback_context.inputs_list[0].id)
        .instance;
    if (opened && picture) {
        window.dlPictureViewer.show(instance, picture);
    } else {
        window.dlPictureViewer.close(instance);
    }
    return window.dash_clientside.no_update;
}
