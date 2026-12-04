// @ts-check
// The cell renderer of a table chart's artifact links (`ARTIFACT_RENDERER` in `table_chart.py`), registered through
// dash-ag-grid's component functions. A cell holds the link as text (what the column sorts and filters by) and, in the
// field beside it, what to draw it from (`_ArtifactLink`): a picture is a thumbnail with the layers logged beside it drawn
// over it, as an image chart draws them (`window.dlLayerLegend`), and any other file is a link named by its file name. Every
// element is built by React from text, never by parsing markup, so a file name is only text.
//
// A click on a thumbnail opens the picture in the table's enlarged view (`_picture_viewer.py`), with its layers; a click
// that asks for a new tab or window (the middle button, or with a modifier key) opens the file itself, as any link does.
window.dashAgGridComponentFunctions = window.dashAgGridComponentFunctions || {};

(() => {
    const h = React.createElement;

    /**
     * A cell's link (`_ArtifactLink`): the file, and the picture it is, if it is one.
     * @typedef {{ href: string, name: string, picture: ViewedPicture | null }} ArtifactLink
     */

    // The table chart an element is in (`table_chart.py`'s root): its instance names its layers' styles and its enlarged view.
    /** @param {Element} element */
    const instanceOf = (element) =>
        /** @type {HTMLElement | null} */ (element.closest(".dl-layered-chart"))?.dataset.dlInstance;

    /** @param {{ picture: ViewedPicture & { name: string } }} props */
    const Thumbnail = ({ picture }) => {
        const image = React.useRef(/** @type {HTMLImageElement | null} */ (null));
        const layers = React.useRef(/** @type {HTMLDivElement | null} */ (null));
        const wanted = JSON.stringify(picture.layers);
        React.useEffect(() => {
            // Drawn once the picture is in the cell, and again only if the layers or the picture change. Named by its table, so
            // the layers a viewer shows or hides in the enlarged view's legend are shown or hidden here too.
            if (!layers.current || !image.current) {
                return;
            }
            const instance = instanceOf(layers.current);
            if (instance) {
                layers.current.dataset.dlInstance = instance;
            }
            window.dlLayerLegend.show(layers.current, image.current, picture.href, JSON.parse(wanted));
        }, [picture.href, wanted]);
        return h(
            "span",
            { className: "dl-layered-picture" },
            h("img", { ref: image, src: picture.href, alt: picture.name }),
            h("div", { ref: layers, className: "dl-image-series-overlay" }),
        );
    };

    // Opens `picture` in the enlarged view of the table the click was in (`table_chart.py`'s `_SHOWN` and `VIEWER_IDS`).
    /**
     * @param {React.MouseEvent<HTMLElement>} event
     * @param {ViewedPicture} picture
     */
    const enlarge = (event, picture) => {
        const instance = instanceOf(event.currentTarget);
        if (
            !instance ||
            event.button !== 0 ||
            event.ctrlKey ||
            event.metaKey ||
            event.shiftKey ||
            event.altKey
        ) {
            return;
        }
        event.preventDefault();
        window.dash_clientside.set_props({ type: "table-chart-shown", instance }, { data: picture });
        window.dash_clientside.set_props({ type: "table-chart-modal", instance }, { opened: true });
    };

    /** @param {AgGridCellProps<unknown, Record<string, ArtifactLink | undefined>> & { colDef: { field: string } }} props */
    window.dashAgGridComponentFunctions.DlboardArtifactLink = (props) => {
        const link = props.data?.[`${props.colDef.field}__link`];
        if (!link) {
            return null;
        }
        const { picture } = link;
        return h(
            "a",
            {
                href: link.href,
                target: "_blank",
                rel: "noopener noreferrer",
                ...(picture && { onClick: (event) => enlarge(event, picture) }),
            },
            picture ? h(Thumbnail, { picture: { ...picture, name: link.name } }) : link.name,
        );
    };
})();
