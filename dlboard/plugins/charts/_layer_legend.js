// @ts-check
// The legend and the viewer's changes over a chart's pictures (an image chart's thumbnails, a table's, and the enlarged view
// of either): which layers are shown, hidden or soloed from a legend on each picture, what each layer holds, and holding a
// picture to peek at it without them. The layers themselves are drawn by `_layered_picture.js` (`window.dlLayeredPicture`),
// which this styles from the chart's defaults and what the viewer has changed (`window.dlChartViewState`).
//
// A chart is any element marked `dl-layered-chart` (`_picture_viewer.py`'s `layered_chart_attributes`), which says what its
// layers are by default and where its viewer's changes are kept. A picture's layers follow it when they are drawn into an
// overlay element that names the chart's instance (`data-dl-instance`).
//
// A plain script, not a clientside callback: an image chart's thumbnails, a table's and the enlarged view draw through `show`.
window.dlLayerLegend = (() => {
    const SVG_NS = "http://www.w3.org/2000/svg";

    /**
     * How a layer is drawn when the viewer has changed nothing, and what the legend calls it (`LayerDefault`).
     * @typedef {LayerStyle & { label: string }} LayerDefault
     * What a viewer has changed in a chart: each layer's style, as far as they changed it.
     * @typedef {{ layers: Record<string, Partial<LayerStyle>> }} ViewerChanges
     */

    /**
     * The element `target` is, or is in, that `selector` matches: none for a target that is not an element.
     * @param {EventTarget | null} target
     * @param {string} selector
     */
    const closest = (target, selector) =>
        target instanceof Element ? /** @type {HTMLElement | null} */ (target.closest(selector)) : null;

    /**
     * @param {string} name
     * @param {Record<string, string | number>} attributes
     */
    const element = (name, attributes) => {
        const el = document.createElementNS(SVG_NS, name);
        for (const [key, value] of Object.entries(attributes)) {
            el.setAttribute(key, String(value));
        }
        return el;
    };

    // A chart's own element, which holds what its layers are by default (`data-dl-defaults`, by the layer's name) and the
    // key its viewer's changes are kept under (`data-dl-view-key`). Found by the chart's instance, since its enlarged view
    // is not inside it.
    /** @param {string | undefined} instance */
    const chartRoot = (instance) =>
        /** @type {HTMLElement | null} */ (
            document.querySelector(`.dl-layered-chart[data-dl-instance="${CSS.escape(instance ?? "")}"]`)
        );

    /**
     * What a chart's viewer changes are kept under: its card's key, or for a chart with none (a preview) this one drawing.
     * @param {HTMLElement} root
     */
    const viewKey = (root) => root.dataset.dlViewKey || `instance:${root.dataset.dlInstance}`;

    /**
     * @param {HTMLElement} root
     * @returns {Partial<ViewerChanges>}
     */
    const viewerState = (root) =>
        /** @type {Partial<ViewerChanges> | null} */ (window.dlChartViewState.read(viewKey(root))) ?? {};

    // How the viewer has chosen to look at a chart, which is no change to it: it never says "View changed", and it is not
    // saved with "Save as default". Whether every overlay is hidden (or peeked past), and whether the legend lists its
    // layers: it starts folded to its title, to leave the picture clear.
    /** @param {HTMLElement} root */
    const looking = (root) => window.dlChartViewState.local(viewKey(root));
    /** @param {HTMLElement} root */
    const overlaysHidden = (root) => looking(root).overlaysHidden === true;
    /**
     * @param {HTMLElement} root
     * @param {boolean} hidden
     */
    const setOverlaysHidden = (root, hidden) =>
        window.dlChartViewState.setLocal(viewKey(root), { overlaysHidden: hidden });
    /** @param {HTMLElement} root */
    const legendOpen = (root) => looking(root).legendOpen === true;
    /** @param {HTMLElement} root */
    const toggleLegend = (root) => {
        window.dlChartViewState.setLocal(viewKey(root), { legendOpen: !legendOpen(root) });
        restyle(root.dataset.dlInstance);
    };

    // What a chart's layers are by default, parsed once for as long as the chart keeps the same `data-dl-defaults`.
    /** @type {WeakMap<HTMLElement, { raw: string, parsed: Record<string, LayerDefault | undefined> }>} */
    const parsedDefaults = new WeakMap();
    /** @param {HTMLElement} root */
    const layerDefaults = (root) => {
        const raw = root.dataset.dlDefaults || "{}";
        let cached = parsedDefaults.get(root);
        if (cached?.raw !== raw) {
            cached = { raw, parsed: JSON.parse(raw) };
            parsedDefaults.set(root, cached);
        }
        return cached.parsed;
    };

    /**
     * The keys of a chart's layers, bottom first: what their styles, and a viewer's changes to them, are kept under.
     * @param {HTMLElement} root
     */
    const layerNames = (root) => Object.keys(layerDefaults(root));
    /**
     * What a layer is called in the legend.
     * @param {HTMLElement} root
     * @param {string} key
     */
    const layerLabel = (root, key) => layerDefaults(root)[key]?.label ?? key;

    /**
     * Changes what a chart's viewer has changed, and draws it.
     * @param {HTMLElement} root
     * @param {(state: ViewerChanges) => void} change
     */
    const changeViewerState = (root, change) => {
        /** @type {ViewerChanges} */
        const state = { layers: {}, ...viewerState(root) };
        change(state);
        window.dlChartViewState.write(viewKey(root), state);
        restyle(root.dataset.dlInstance);
    };

    /**
     * How layer `name` of the chart `root` is by itself: as the chart has it, over which the viewer's change.
     * @param {HTMLElement} root
     * @param {string} name
     * @returns {LayerStyle}
     */
    const layerStyle = (root, name) => {
        const defaults = layerDefaults(root)[name] ?? { hidden: false, opacity: 1 };
        return { ...defaults, ...viewerState(root).layers?.[name] };
    };

    /**
     * How it is drawn now: the same, but hidden if the viewer has hidden every overlay.
     * @param {HTMLElement} root
     * @param {string} name
     * @returns {LayerStyle}
     */
    const effectiveStyle = (root, name) => {
        const style = layerStyle(root, name);
        return { ...style, hidden: style.hidden || overlaysHidden(root) };
    };

    // The icons are drawn with DOM calls like everything else here, never by parsing markup.
    /** @param {string[]} paths */
    const icon = (paths) => {
        const svg = element("svg", {
            viewBox: "0 0 24 24",
            width: 15,
            height: 15,
            fill: "none",
            stroke: "currentColor",
            "stroke-width": 2,
            "stroke-linecap": "round",
            "stroke-linejoin": "round",
            "aria-hidden": "true",
        });
        for (const d of paths) {
            svg.append(element("path", { d }));
        }
        return svg;
    };
    const EYE = [
        "M10 12a2 2 0 1 0 4 0a2 2 0 0 0 -4 0",
        "M21 12c-2.4 4 -5.4 6 -9 6c-3.6 0 -6.6 -2 -9 -6c2.4 -4 5.4 -6 9 -6c3.6 0 6.6 2 9 6",
    ];
    const EYE_OFF = [
        "M10.585 10.587a2 2 0 0 0 2.829 2.828",
        "M16.681 16.673a8.717 8.717 0 0 1 -4.681 1.327c-3.6 0 -6.6 -2 -9 -6c1.272 -2.12 2.712 -3.678 4.32 -4.674m2.86 -1.146a9.055 9.055 0 0 1 1.82 -.18c3.6 0 6.6 2 9 6c-.666 1.11 -1.379 2.067 -2.138 2.87",
        "M3 3l18 18",
    ];

    /**
     * @template {keyof HTMLElementTagNameMap} K
     * @param {K} tag
     * @param {string} className
     * @param {string} [text]
     * @returns {HTMLElementTagNameMap[K]}
     */
    const make = (tag, className, text) => {
        const el = document.createElement(tag);
        el.className = className;
        if (text !== undefined) {
            el.textContent = text;
        }
        return el;
    };

    /**
     * What a layer's toggle says when hovered: what it does, or that this picture's layer did not load.
     * @param {string} label
     * @param {boolean} failed
     */
    const toggleTitle = (label, failed) =>
        failed
            ? `${label} did not load for this picture.`
            : `Show or hide ${label}. Shift-click to show only ${label}.`;

    // The legend of one picture, built once for its layers: the eye (every overlay, and peek), then a row for each layer with
    // a toggle and, beneath, the classes it holds. After that it is only updated, so a click is never on an element that
    // has been replaced since the press.
    /**
     * @param {HTMLElement} legend
     * @param {HTMLElement} root
     * @param {string[]} keys
     */
    const buildLegend = (legend, root, keys) => {
        const eye = make("button", "dl-layer-eye");
        eye.type = "button";
        eye.dataset.dlHint = "Hide or show every overlay. Hold to peek at the picture without them.";
        eye.setAttribute("aria-label", "Overlays");
        const shown = icon(EYE);
        shown.classList.add("dl-eye-shown");
        const hidden = icon(EYE_OFF);
        hidden.classList.add("dl-eye-hidden");
        eye.append(shown, hidden);
        const rows = make("div", "dl-layer-rows");
        for (const key of keys) {
            const label = layerLabel(root, key);
            const row = make("div", "dl-layer-row");
            row.dataset.dlLayer = key;
            const toggle = make("button", "dl-layer-toggle");
            toggle.type = "button";
            toggle.dataset.dlHint = toggleTitle(label, false);
            toggle.append(make("span", "dl-layer-box"), make("span", "dl-layer-name", label));
            row.append(toggle, make("span", "dl-layer-classes"));
            rows.append(row);
        }
        const title = make("button", "dl-layer-title", "Layers");
        title.type = "button";
        title.dataset.dlHint = "Show or hide the list of layers";
        const head = make("div", "dl-layer-head");
        head.append(eye, title);
        legend.replaceChildren(head, rows);
    };

    // The box a picture and its legend are laid out in: a thumbnail, or the enlarged view. The legend is anchored to the
    // corner of it (see the CSS), whatever the picture in it, which may be tiny, or zoomed out to its own size.
    /** @param {HTMLElement} overlay */
    const frameOf = (overlay) => overlay.closest(".dl-image-series-thumb, .dl-image-series-viewer");

    /**
     * The layers drawn into an overlay element, bottom first.
     * @param {HTMLElement} overlay
     */
    const holdersOf = (overlay) =>
        /** @type {NodeListOf<HTMLElement>} */ (overlay.querySelectorAll(":scope > .dl-image-series-layer"));

    /**
     * Brings the legend over one picture up to date: what is shown, what this picture has nothing for or could not load,
     * and what each layer holds.
     * @param {HTMLElement} overlay
     */
    const updateLegend = (overlay) => {
        const legend = /** @type {HTMLElement | null | undefined} */ (
            frameOf(overlay)?.querySelector(":scope > .dl-layer-legend")
        );
        const root = chartRoot(overlay.dataset.dlInstance);
        if (!legend || !root) {
            return;
        }
        const names = layerNames(root);
        if (legend.dataset.layers !== names.join("\n")) {
            buildLegend(legend, root, names);
            legend.dataset.layers = names.join("\n");
        }
        legend.querySelector(".dl-layer-eye")?.setAttribute("aria-pressed", String(!overlaysHidden(root)));
        legend.toggleAttribute("data-dl-open", legendOpen(root));
        const holders = new Map([...holdersOf(overlay)].map((h) => [h.dataset.dlLayer, h]));
        for (const row of /** @type {NodeListOf<HTMLElement>} */ (legend.querySelectorAll(".dl-layer-row"))) {
            const name = row.dataset.dlLayer ?? "";
            const holder = holders.get(name);
            const failed = holder?.hasAttribute("data-dl-failed") ?? false;
            const toggle = /** @type {HTMLElement} */ (row.querySelector(".dl-layer-toggle"));
            toggle.setAttribute("aria-pressed", String(!layerStyle(root, name).hidden));
            toggle.dataset.dlHint = toggleTitle(layerLabel(root, name), failed);
            row.toggleAttribute("data-dl-absent", !holder);
            row.toggleAttribute("data-dl-failed", failed);
            // The classes of a layer that is not shown are not on the picture, so they are not listed.
            const classes = holder && !holder.hidden ? (holder.dlClasses ?? []) : [];
            const target = /** @type {HTMLElement} */ (row.querySelector(".dl-layer-classes"));
            const signature = JSON.stringify(classes);
            if (target.dataset.classes !== signature) {
                target.dataset.classes = signature;
                target.replaceChildren(
                    ...classes.map(({ label, color }) => {
                        const entry = make("span", "dl-class");
                        const swatch = make("span", "dl-class-swatch");
                        swatch.style.background = color;
                        entry.append(swatch, label);
                        return entry;
                    }),
                );
            }
        }
    };

    // Applies the chart's styles to every layer of one overlay element (a thumbnail's, or the enlarged view's), and brings
    // the legend over it up to date.
    /** @param {HTMLElement} overlay */
    const restyleOverlay = (overlay) => {
        const root = chartRoot(overlay.dataset.dlInstance);
        if (!root) {
            return;
        }
        for (const holder of holdersOf(overlay)) {
            window.dlLayeredPicture.applyStyle(holder, effectiveStyle(root, holder.dataset.dlLayer ?? ""));
        }
        updateLegend(overlay);
    };

    /**
     * Applies them to a whole chart: its thumbnails and its enlarged view. A chart that draws marks its card, which shows
     * its "View changed" bar if the viewer has changed it.
     * @param {string | undefined} instance
     */
    const restyle = (instance) => {
        const root = chartRoot(instance);
        if (root?.dataset.dlViewKey) {
            window.dlChartViewState.mark(root.dataset.dlViewKey);
        }
        for (const overlay of /** @type {NodeListOf<HTMLElement>} */ (
            document.querySelectorAll(
                `.dl-image-series-overlay[data-dl-instance="${CSS.escape(instance ?? "")}"]`,
            )
        )) {
            restyleOverlay(overlay);
        }
    };

    // Draws `layers` (bottom first) over `picture`, which is showing `pictureUrl`, into `layer` (see
    // `window.dlLayeredPicture.show`), each as this chart's defaults and its viewer's changes have it, and brings the legend
    // up to date.
    /**
     * @param {HTMLElement} layer
     * @param {HTMLImageElement} picture
     * @param {string} pictureUrl
     * @param {DrawnLayer[]} layers
     */
    const show = (layer, picture, pictureUrl, layers) => {
        const root = chartRoot(layer.dataset.dlInstance);
        window.dlLayeredPicture.show(layer, picture, pictureUrl, layers, (name) =>
            root ? effectiveStyle(root, name) : { hidden: false, opacity: 1 },
        );
        updateLegend(layer);
    };

    // A shapes layer has been drawn: what it holds is now known to the legend.
    document.addEventListener("dl-layer-drawn", ({ target }) => {
        const overlay = closest(target, ".dl-image-series-overlay");
        if (overlay) {
            updateLegend(overlay);
        }
    });

    // Shows `name` alone, or if it is the only one shown already, every layer again: for comparing one layer with the rest.
    /**
     * @param {HTMLElement} root
     * @param {string} name
     */
    const solo = (root, name) => {
        const names = layerNames(root);
        const alone = names.every((other) => (other === name) === !layerStyle(root, other).hidden);
        setOverlaysHidden(root, false);
        changeViewerState(root, (state) => {
            for (const other of names) {
                state.layers[other] = { hidden: alone ? false : other !== name };
            }
        });
    };

    // Peek: holding a picture (or the eye) for a moment shows the picture without its layers until it is let go, to see
    // what is under them. The click that ends a hold is not a click: it would open the picture, or toggle the eye.
    const PEEK_MS = 250;
    const SWALLOW_MS = 400;
    /** @type {{ targets: Element[], active: boolean, timer: ReturnType<typeof setTimeout> } | null} */
    let peek = null;
    let swallowing = false;

    /**
     * The chart a legend is about, which the enlarged view's is not inside: it says which by its instance.
     * @param {HTMLElement} element
     */
    const rootOfLegend = (element) => {
        const legend = closest(element, ".dl-layer-legend");
        return legend && chartRoot(legend.dataset.dlInstance);
    };

    // The legend. A click on a layer's row shows or hides that layer, for this viewer: kept in the browser, and saved as the
    // chart's own only if the viewer asks to. The eye hides every layer, or shows them again. It is handled before the
    // picture sees it, as a click on the legend is not a click on the picture (which opens it).
    document.addEventListener(
        "click",
        (event) => {
            const held = closest(event.target, ".dl-layer-eye, .dl-image-series-thumb");
            if (swallowing && held) {
                swallowing = false;
                event.stopPropagation();
                event.preventDefault();
                return;
            }
            const button = closest(event.target, ".dl-layer-legend button");
            const root = button && rootOfLegend(button);
            if (!root) {
                return;
            }
            event.stopPropagation();
            if (button.classList.contains("dl-layer-eye")) {
                setOverlaysHidden(root, !overlaysHidden(root));
                restyle(root.dataset.dlInstance);
                return;
            }
            if (button.classList.contains("dl-layer-title")) {
                toggleLegend(root);
                return;
            }
            const name = closest(button, ".dl-layer-row")?.dataset.dlLayer ?? "";
            if (event.shiftKey) {
                solo(root, name);
                return;
            }
            const hidden = !layerStyle(root, name).hidden;
            if (!hidden) {
                setOverlaysHidden(root, false); // showing a layer means seeing it
            }
            changeViewerState(root, (state) => {
                state.layers[name] = { hidden };
            });
        },
        true,
    );

    document.addEventListener("pointerdown", (event) => {
        const eye = closest(event.target, ".dl-layer-eye");
        if (!eye && closest(event.target, ".dl-layer-legend")) {
            return; // pressing a layer's row is not holding the picture
        }
        const held = eye ?? closest(event.target, ".dl-image-series-thumb");
        const root = eye ? rootOfLegend(eye) : closest(held, ".dl-layered-chart");
        if (!root) {
            return;
        }
        // The chart, and its enlarged view if it is open: the view is not inside the chart.
        const instance = CSS.escape(root.dataset.dlInstance ?? "");
        const targets = [
            root,
            ...document.querySelectorAll(`.dl-image-series-viewer[data-dl-instance="${instance}"]`),
        ];
        const pressed = {
            targets,
            active: false,
            timer: setTimeout(() => {
                pressed.active = true;
                for (const target of targets) {
                    target.setAttribute("data-dl-peek", "");
                }
            }, PEEK_MS),
        };
        peek = pressed;
    });
    const endPeek = () => {
        if (!peek) {
            return;
        }
        clearTimeout(peek.timer);
        if (peek.active) {
            for (const target of peek.targets) {
                target.removeAttribute("data-dl-peek");
            }
            swallowing = true;
            setTimeout(() => {
                swallowing = false;
            }, SWALLOW_MS);
        }
        peek = null;
    };
    document.addEventListener("pointerup", endPeek);
    document.addEventListener("pointercancel", endPeek);
    // A long press on a touch screen opens a menu, which a peek must not.
    document.addEventListener("contextmenu", (event) => {
        if (peek?.active) {
            event.preventDefault();
        }
    });

    // The viewer's changes were dropped (Reset) or saved: every chart of that key draws what it has now.
    document.addEventListener("dl-chart-view-state", (event) => {
        const { key } = /** @type {CustomEvent<{ key: string }>} */ (event).detail;
        for (const root of /** @type {NodeListOf<HTMLElement>} */ (
            document.querySelectorAll(".dl-layered-chart")
        )) {
            if (viewKey(root) === key) {
                restyle(root.dataset.dlInstance);
            }
        }
    });

    return { show, restyle };
})();
