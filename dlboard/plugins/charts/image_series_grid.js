// Builds an image chart's thumbnails in the browser: a block a run (its name, its picture with what is drawn over it and the
// legend, and its caption), a page of runs at a time, into the chart's grid. The chart sends what to show in its
// `image-series-data` store, bounded by the server (one page of runs is all it draws, one window of steps all it has);
// building the blocks here, not as a handful of Dash components a run, is what keeps a panel of image charts quick to
// open: dash-renderer mounts components at a cost that grows with the square of their number (#867).
//
// The scrub (`image_series_scrub.js`) calls `draw` whenever the slider, the pager or the chart's data change. A click on a
// thumbnail opens the enlarged view on its run. A click the legend handled, or one that ended a peek, never gets here:
// `_layer_legend.js` stops it first.
window.dlImageSeriesGrid = (() => {
    // A pattern-matching id is the element's DOM id as JSON with its keys sorted.
    /**
     * @param {string} instance
     * @param {string} type
     */
    const domId = (instance, type) => JSON.stringify({ instance, type });

    /**
     * @template {keyof HTMLElementTagNameMap} K
     * @param {K} tag
     * @param {string} className
     * @param {string} [text]
     * @returns {HTMLElementTagNameMap[K]}
     */
    const make = (tag, className, text) => {
        const element = document.createElement(tag);
        element.className = className;
        if (text !== undefined) {
            element.textContent = text;
        }
        return element;
    };

    // One run's block, empty of its picture and caption, which `show` fills in for the slider's step.
    /**
     * @param {string} instance
     * @param {ImageSeriesData} data
     * @param {ImageGridLayout} layout
     * @param {string} run
     */
    const block = (instance, data, layout, run) => {
        const holder = make("div", "dl-image-series-run");
        const name = make("p", "dl-image-series-run-name", data.per_run_names?.[run] ?? `Run ${run}`);
        // The run's color and dash, as every chart marks it: several classes (`series_swatch_class`).
        name.classList.add(...(data.per_run_swatches?.[run] ?? "").split(" ").filter(Boolean));
        const thumb = make("div", "dl-image-series-thumb");
        thumb.dataset.dlRun = run;
        const picture = make("img", "dl-image-series-picture");
        picture.decoding = "async";
        const layers = make("div", "dl-image-series-overlay");
        layers.dataset.dlInstance = instance;
        thumb.append(picture, layers);
        if (layout.layered) {
            const legend = make("div", "dl-layer-legend");
            legend.dataset.dlInstance = instance;
            thumb.append(legend);
        }
        holder.append(name, thumb);
        if (layout.tagged) {
            holder.append(make("p", "dl-image-series-caption"));
        }
        return holder;
    };

    // Shows run `run`'s picture at `step` in its block, with its caption and what is drawn over it. A step outside the window
    // of pictures the chart has keeps the picture on show (and its caption) until its window arrives.
    //
    // It shows the picture's thumbnail, asked for by the picture's own URL (`thumbnail_query`): the server answers with the
    // picture itself if it has none (#783). What is drawn over it is the picture's, found by the picture's URL.
    /**
     * @param {Element} holder
     * @param {ImageSeriesData} data
     * @param {string} run
     * @param {number} step
     */
    const show = (holder, data, run, step) => {
        const thumb = /** @type {HTMLElement} */ (holder.querySelector(".dl-image-series-thumb"));
        const picture = /** @type {HTMLImageElement} */ (thumb.querySelector("img"));
        const chosen = window.dlPictureViewer.stepOf(data, run, step);
        const url = data.per_run_urls[run]?.[String(chosen)];
        if (url !== undefined) {
            picture.dataset.dlPicture = url;
        }
        const shown = picture.dataset.dlPicture;
        const src = shown ? `${shown}&${data.grid.thumbnail_query}` : "";
        // A picture that is about to change gets a spinner over its thumbnail until the new picture has loaded, when its
        // turn comes (`_picture_loads.js`). Only the picture last asked for clears it: one that the slider has left behind
        // while it loaded is shown, but is not the one waited for.
        // One whose window has not arrived is another step's, so it gets the spinner too, until the window brings its own.
        if (url === undefined) {
            thumb.setAttribute("data-dl-loading", "");
        } else if (picture.getAttribute("src") === src) {
            window.dlPictureLoads.forget(picture);
            thumb.toggleAttribute("data-dl-loading", !picture.complete);
        } else {
            thumb.setAttribute("data-dl-loading", "");
            const load = () =>
                new Promise((settle) => {
                    picture.onload = settle;
                    picture.onerror = settle;
                    picture.setAttribute("src", src);
                }).then(() => {
                    if (picture.dataset.dlPicture === url) {
                        thumb.removeAttribute("data-dl-loading");
                    }
                });
            window.dlPictureLoads.queue(picture, thumb, load);
        }
        const caption = holder.querySelector(".dl-image-series-caption");
        if (caption && url !== undefined) {
            caption.textContent = data.per_run_captions[run]?.[String(chosen)] ?? "";
        }
        window.dlLayerLegend.show(
            /** @type {HTMLElement} */ (thumb.querySelector(".dl-image-series-overlay")),
            picture,
            src,
            (shown && data.overlays[shown]) || [],
        );
    };

    // Draws chart `instance`'s page `page` (from 1) of runs at `step`: the blocks are built anew only when the page's runs
    // change, so moving the slider swaps pictures without rebuilding anything.
    /**
     * @param {string} instance
     * @param {ImageSeriesData} data
     * @param {number} step
     * @param {number | null} page
     */
    const draw = (instance, data, step, page) => {
        const grid = document.getElementById(domId(instance, "image-series-grid"));
        if (!grid) {
            return;
        }
        const layout = data.grid;
        const first = (Math.max(page || 1, 1) - 1) * layout.page_size;
        const runs = layout.runs.slice(first, first + layout.page_size);
        if (grid.dataset.dlRuns !== runs.join(",")) {
            grid.replaceChildren(...runs.map((run) => block(instance, data, layout, run)));
            grid.dataset.dlRuns = runs.join(",");
            // No more columns than runs; the panel may have changed how many it has since the chart was drawn.
            const columns = Number(grid.dataset.dlColumns) || layout.columns;
            grid.style.setProperty("--sg-cols", String(Math.max(Math.min(columns, runs.length), 1)));
        }
        runs.forEach((run, i) => {
            show(grid.children[i], data, run, step);
        });
        // The legend says what each layer is doing, which the viewer may have changed before this chart was drawn.
        window.dlLayerLegend.restyle(instance);
    };

    document.addEventListener("click", (event) => {
        const thumb = window.dlDom.closest(event.target, ".dl-image-series-grid .dl-image-series-thumb");
        if (!thumb) {
            return;
        }
        const { instance } = JSON.parse(/** @type {Element} */ (thumb.closest(".dl-image-series-grid")).id);
        window.dash_clientside.set_props(
            { instance, type: "image-series-modal-run" },
            { data: thumb.dataset.dlRun },
        );
        window.dash_clientside.set_props({ instance, type: "image-series-modal" }, { opened: true });
    });

    return { draw };
})();
