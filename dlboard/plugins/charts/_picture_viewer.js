// @ts-check
// The enlarged view of a picture (`_picture_viewer.py`): zoomed and panned, with its layers staying registered to it. An image
// chart's is moved through the chart's steps and runs from the keyboard (`open`); a table's shows the one picture clicked
// (`show`).
//
// The picture and its layers are one box (`.dl-zoom-content`) that is moved and scaled as a whole by a CSS transform, so
// neither is resized and the layers line up at any zoom. The legend and the zoom controls are outside it, and stay put.
//
// A plain script, not a clientside callback: the callbacks of `image_series.py` and `table_chart.py` call `open` or `show`,
// `close` and `drawLayers`, and the events of the view are handled here, on the document, as the legend's are
// (`_layer_legend.js`).
window.dlPictureViewer = (() => {
    // The most a picture can be magnified, in screen pixels to a picture pixel; and the least that a picture already shown
    // larger than it is can still be zoomed into, as a factor of how it fits.
    const MAX_PIXELS_PER_PIXEL = 64;
    const MIN_ZOOM_RANGE = 8;
    // How far a turn of the wheel (or a pinch on a trackpad, which the browser sends as a Ctrl-wheel) zooms.
    const WHEEL_ZOOM = 0.002;
    const PINCH_ZOOM = 0.01;
    // The zoom slider is logarithmic, so each part of it is the same factor of zoom.
    const SLIDER_STEPS = 1000;
    // A press that moves less than this many pixels is a click, not the start of a pan.
    const DRAG_PX = 3;

    const VIEWER = ".dl-image-series-viewer";
    const SHELF = ".dl-layer-legend, .dl-zoom-controls, .dl-view-nav";

    /**
     * A viewer: the view's own element, and the timer of the spinner it shows while a picture is slow to load.
     * @typedef {HTMLElement & { dlLoaderTimer?: ReturnType<typeof setTimeout> }} Viewer
     * Where a viewer's picture is: `scale` times its fitted size, moved by (`x`, `y`) from the box's corner.
     * @typedef {{ scale: number, x: number, y: number }} View
     */

    /**
     * @param {number} value
     * @param {number} low
     * @param {number} high
     */
    const clamp = (value, low, high) => Math.min(Math.max(value, low), high);

    /**
     * The element `target` is, or is in, that `selector` matches: none for a target that is not an element.
     * @param {EventTarget | null | undefined} target
     * @param {string} selector
     */
    const closest = (target, selector) =>
        target instanceof Element ? /** @type {HTMLElement | null} */ (target.closest(selector)) : null;

    /**
     * The element under `root` that `selector` matches, which the view's layout always has: a layout without one is
     * broken, and says which part it lacks.
     * @param {ParentNode} root
     * @param {string} selector
     * @returns {HTMLElement}
     */
    const part = (root, selector) => {
        const found = root.querySelector(selector);
        if (!(found instanceof HTMLElement)) {
            throw new Error(`picture viewer: no ${selector}`);
        }
        return found;
    };

    /**
     * @param {string} instance
     * @returns {Viewer | null}
     */
    const viewerOf = (instance) =>
        document.querySelector(`${VIEWER}[data-dl-instance="${CSS.escape(instance)}"]`);

    /** @type {WeakMap<Element, View>} */
    const views = new WeakMap();
    /** @param {Element} viewer */
    const viewOf = (viewer) => {
        let view = views.get(viewer);
        if (!view) {
            view = { scale: 1, x: 0, y: 0 };
            views.set(viewer, view);
        }
        return view;
    };

    /**
     * The picture a viewer shows is its first `<img>`: the layers' pictures come after it.
     * @param {Element} viewer
     */
    const pictureOf = (viewer) => /** @type {HTMLImageElement} */ (viewer.querySelector("img"));

    // How the picture sits in the viewer at no zoom (`scale` 1): `base` is screen pixels to a picture pixel when it is
    // letterboxed to the view. A picture that fit makes larger than it is can be zoomed out as far as its own size (`minScale`).
    // Nothing until the picture has loaded.
    /** @param {Element} viewer */
    const geometry = (viewer) => {
        const picture = pictureOf(viewer);
        const [width, height] = [viewer.clientWidth, viewer.clientHeight];
        if (!picture?.naturalWidth || !width || !height) {
            return null;
        }
        const base = Math.min(width / picture.naturalWidth, height / picture.naturalHeight);
        return {
            width,
            height,
            base,
            minScale: Math.min(1, 1 / base),
            maxScale: Math.max(MIN_ZOOM_RANGE, MAX_PIXELS_PER_PIXEL / base),
        };
    };

    // Where a picture `scale` times the view can sit along one axis of `extent`: anywhere that keeps it covering the view, or
    // in the middle of it if it is smaller.
    /**
     * @param {number} offset
     * @param {number} extent
     * @param {number} scale
     */
    const placed = (offset, extent, scale) =>
        scale < 1 ? (extent * (1 - scale)) / 2 : clamp(offset, extent * (1 - scale), 0);

    /**
     * @param {string} className
     * @param {string} text
     * @param {string} hint
     */
    const button = (className, text, hint) => {
        const el = document.createElement("button");
        el.type = "button";
        el.className = className;
        el.textContent = text;
        el.dataset.dlHint = hint; // shown by the page's one floating hint (`serve/hint.js`)
        return el;
    };

    // The zoom controls: fit, a slider, the level, and one picture pixel to a screen pixel. Built once, when first needed.
    /** @param {Element} bar */
    const buildControls = (bar) => {
        const slider = document.createElement("input");
        slider.type = "range";
        slider.className = "dl-zoom-slider";
        slider.min = "0";
        slider.max = String(SLIDER_STEPS);
        slider.value = "0";
        slider.setAttribute("aria-label", "Zoom");
        const level = document.createElement("span");
        level.className = "dl-zoom-level";
        bar.append(
            button(
                "dl-zoom-fit",
                "Fit",
                "Fit the whole picture in the view. Double-click the picture does the same.",
            ),
            slider,
            level,
            button(
                "dl-zoom-native",
                "100%",
                "Show the picture at its own size: a pixel of it to a pixel of the screen.",
            ),
        );
    };

    // Draws the view: the transform, and the controls. (The legend is not part of it: it stays in the view's corner.)
    /** @param {Element} viewer */
    const apply = (viewer) => {
        const view = viewOf(viewer);
        const bar = viewer.querySelector(".dl-zoom-controls");
        if (bar && !bar.firstChild) {
            buildControls(bar);
        }
        const geo = geometry(viewer);
        if (geo) {
            view.scale = clamp(view.scale, geo.minScale, geo.maxScale);
            view.x = placed(view.x, geo.width, view.scale);
            view.y = placed(view.y, geo.height, view.scale);
        }
        part(viewer, ".dl-zoom-content").style.transform =
            `translate(${view.x}px, ${view.y}px) scale(${view.scale})`;
        viewer.toggleAttribute("data-dl-zoomed", view.scale > 1);
        if (geo && bar) {
            /** @type {HTMLInputElement} */ (part(bar, ".dl-zoom-slider")).value = String(
                Math.round(
                    (Math.log(view.scale / geo.minScale) / Math.log(geo.maxScale / geo.minScale)) *
                        SLIDER_STEPS,
                ),
            );
            part(bar, ".dl-zoom-level").textContent = `${Math.round(view.scale * geo.base * 100)}%`;
        }
    };

    /**
     * Zooms to `scale`, keeping the point (`x`, `y`) of the view (the centre, if none) where it is.
     * @param {Element} viewer
     * @param {number} scale
     */
    const zoomTo = (viewer, scale, x = viewer.clientWidth / 2, y = viewer.clientHeight / 2) => {
        const geo = geometry(viewer);
        const view = viewOf(viewer);
        if (!geo) {
            return;
        }
        const next = clamp(scale, geo.minScale, geo.maxScale);
        view.x = x - ((x - view.x) * next) / view.scale;
        view.y = y - ((y - view.y) * next) / view.scale;
        view.scale = next;
        apply(viewer);
    };

    /** @param {Element} viewer */
    const fit = (viewer) => {
        Object.assign(viewOf(viewer), { scale: 1, x: 0, y: 0 });
        apply(viewer);
    };

    /**
     * The step a run shows when the slider is at `step`: the latest it has at or before it, else its first.
     * @param {ImageSeriesData} data
     * @param {string} run
     * @param {number} step
     */
    const stepOf = (data, run, step) => {
        const steps = data.per_run_steps[run];
        return steps.filter((at) => at <= step).pop() ?? steps[0];
    };

    /**
     * What the enlarged view is showing, by chart instance: only while it is open, and what the keyboard moves from.
     * @type {Map<string, { data: ImageSeriesData, run: string, step: number }>}
     */
    const opened = new Map();

    /**
     * Every step any run has, in order: what the chart's slider stops at, and what the timeline is a scale of.
     * @type {WeakMap<ImageSeriesData, number[]>}
     */
    const allSteps = new WeakMap();
    /** @param {ImageSeriesData} data */
    const stepsOf = (data) => {
        let steps = allSteps.get(data);
        if (!steps) {
            steps = [...new Set(Object.values(data.per_run_steps).flat())].sort((a, b) => a - b);
            allSteps.set(data, steps);
        }
        return steps;
    };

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

    // The tags of the picture on show as a table, a row each; nothing, and so no room taken, for a picture with none.
    /**
     * @param {Element} panel
     * @param {Record<string, string>} tags
     */
    const showTags = (panel, tags) => {
        const rows = Object.entries(tags).map(([name, value]) => {
            const row = document.createElement("tr");
            row.append(make("th", "dl-view-tag-name", name), make("td", "dl-view-tag-value", value));
            return row;
        });
        const table = make("table", "dl-view-tag-table");
        table.append(...rows);
        panel.replaceChildren(...(rows.length ? [make("div", "dl-view-tags-title", "Tags"), table] : []));
    };

    // The timeline under the picture: a scale of the chart's steps to scrub along, as the chart's own slider is. Built once.
    /**
     * @param {Element} bar
     * @param {number[]} steps
     * @param {number} step
     */
    const showTimeline = (bar, steps, step) => {
        if (!bar.firstChild) {
            const range = make("input", "dl-timeline-slider");
            range.type = "range";
            range.min = "0";
            range.step = "1";
            range.setAttribute("aria-label", "Step");
            bar.append(range, make("span", "dl-timeline-label"));
        }
        const range = /** @type {HTMLInputElement} */ (part(bar, ".dl-timeline-slider"));
        range.max = String(steps.length - 1);
        // Not while it is being dragged: the chart answers a step behind the hand, and would pull it back.
        if (!range.matches(":active")) {
            range.value = String(steps.indexOf(step));
        }
    };

    /**
     * @param {string} instance
     * @param {string} className
     */
    const partOf = (instance, className) =>
        part(document, `.${className}[data-dl-instance="${CSS.escape(instance)}"]`);

    /**
     * The title and the tags of the picture on show: its run, in the run's color (`swatch`), where it was logged, and its
     * tags.
     * @param {string} instance
     * @param {{ run: string, swatch: string, at: string, tags: Record<string, string> }} shown
     */
    const showTitle = (instance, { run, swatch, at, tags }) => {
        const title = partOf(instance, "dl-view-title");
        const runName = part(title, ".dl-view-run");
        runName.textContent = run;
        runName.className = `dl-view-run ${swatch}`;
        part(title, ".dl-view-step").textContent = at;
        showTags(partOf(instance, "dl-view-tags"), tags);
    };

    /**
     * Draws everything about an image chart's picture on show that is not the picture: title, tags, timeline, and where
     * the buttons can go.
     * @param {string} instance
     * @param {ImageSeriesData} data
     * @param {string} run
     * @param {number} step
     * @param {number} shown
     */
    const showDetails = (instance, data, run, step, shown) => {
        const axis = data.x_axis;
        showTitle(instance, {
            run: data.per_run_names?.[run] ?? `Run ${run}`,
            swatch: data.per_run_swatches?.[run] ?? "",
            at: `${axis} ${shown}`,
            tags: data.per_run_tags?.[run]?.[String(shown)] ?? {},
        });
        const steps = stepsOf(data);
        const bar = partOf(instance, "dl-view-timeline");
        showTimeline(bar, steps, step);
        part(bar, ".dl-timeline-label").textContent = `${axis} ${step}`;
        const at = steps.indexOf(step);
        const viewer = viewerOf(instance);
        if (viewer) {
            /** @type {HTMLButtonElement} */ (part(viewer, ".dl-view-prev")).disabled = at <= 0;
            /** @type {HTMLButtonElement} */ (part(viewer, ".dl-view-next")).disabled =
                at >= steps.length - 1;
        }
    };

    // How long a picture is waited for before the view says so with a spinner: a picture that is there at once, or nearly, is
    // no cause to flash one at every step scrubbed through.
    const LOADER_DELAY_MS = 150;
    // The most often the chart's slider is moved while the timeline or the keys drive it: each move draws every thumbnail.
    const STEP_INTERVAL_MS = 80;

    // The picture `run` shows at the slider's `step`, which the enlarged view is now showing, with its title, tags and
    // timeline. Opened afresh, it fits the picture to the view; moved along the steps or runs it keeps its zoom, to compare
    // the same place. The picture itself is `showPicture`'s: nothing is returned for the callback to set.
    /**
     * @param {string} instance
     * @param {ImageSeriesData} data
     * @param {string} run
     * @param {number} step
     */
    const open = (instance, data, run, step) => {
        const viewer = viewerOf(instance);
        if (viewer && !opened.has(instance)) {
            fit(viewer);
        }
        opened.set(instance, { data, run, step });
        const shown = stepOf(data, run, step);
        showDetails(instance, data, run, step, shown);
        // A step outside the window of pictures the chart has (#364) keeps the picture on show until its window arrives.
        const url = data.per_run_urls[run]?.[String(shown)];
        if (viewer && url !== undefined) {
            showPicture(instance, viewer, url);
            prefetchAround(data, run, step);
        }
    };

    // One picture, which the enlarged view is now showing fitted to it, with its title and tags: a table's, which has no steps
    // or runs to move through. `picture` is the cell's link (`_ArtifactLink` in `table_chart.py`).
    /**
     * @param {string} instance
     * @param {ViewedPicture} picture
     */
    const show = (instance, picture) => {
        const viewer = viewerOf(instance);
        if (!viewer) {
            return;
        }
        fit(viewer);
        part(partOf(instance, "dl-view-title"), ".dl-view-chart").textContent = picture.title;
        showTitle(instance, {
            run: picture.run,
            swatch: picture.swatch,
            at: picture.step === null ? "" : `step ${picture.step}`,
            tags: picture.tags,
        });
        showPicture(instance, viewer, picture.href);
    };

    // The picture most recently asked for, by instance: one that is overtaken while it loads is dropped.
    /** @type {Map<string, string>} */
    const latestPicture = new Map();

    // Shows the picture at `url`. It is loaded and decoded off screen first and put in place only then, so the one on show stays
    // until the next can replace it, with no blank or half-drawn picture between, and a step that is overtaken by the next
    // while scrubbing costs nothing more than its download. If it takes a while to download, the one on show is dimmed with a
    // spinner over it (as a thumbnail has) until the new one is in. A picture the browser holds already is not downloaded at
    // all, so it never shows the spinner, however long a busy page takes to put it in place (#648).
    /**
     * @param {string} instance
     * @param {Viewer} viewer
     * @param {string} url
     */
    const showPicture = (instance, viewer, url) => {
        const picture = pictureOf(viewer);
        latestPicture.set(instance, url);
        clearTimeout(viewer.dlLoaderTimer);
        if (picture.getAttribute("src") === url) {
            viewer.removeAttribute("data-dl-loading");
            return;
        }
        const incoming = new Image();
        incoming.src = url;
        if (!incoming.complete) {
            viewer.dlLoaderTimer = setTimeout(
                () => viewer.setAttribute("data-dl-loading", ""),
                LOADER_DELAY_MS,
            );
        }
        const settle = () => {
            if (picture.getAttribute("src") === url) {
                clearTimeout(viewer.dlLoaderTimer);
                viewer.removeAttribute("data-dl-loading");
            }
        };
        picture.onload = settle;
        picture.onerror = settle;
        // Decoded, or failed: either way the picture is put in place, to show it or to say it did not load.
        incoming
            .decode()
            .catch(() => undefined)
            .then(() => {
                if (latestPicture.get(instance) === url) {
                    // The picture's Dash id, which the view names (`data-dl-picture`), so the chart's callbacks see it change.
                    window.dash_clientside.set_props(JSON.parse(viewer.dataset.dlPicture ?? "null"), {
                        src: url,
                    });
                }
            });
    };

    // The pictures a step either side of this one are fetched ahead of the move, so stepping on is not a wait.
    /**
     * @param {ImageSeriesData} data
     * @param {string} run
     * @param {number} step
     */
    const prefetchAround = (data, run, step) => {
        const steps = stepsOf(data);
        const at = steps.indexOf(step);
        for (const near of [steps[at - 1], steps[at + 1]]) {
            const url =
                near === undefined ? undefined : data.per_run_urls[run]?.[String(stepOf(data, run, near))];
            if (url !== undefined) {
                new Image().src = url;
            }
        }
    };

    // Forgets what was open, which is what stops the keyboard moving it. It is left as it is while it fades out.
    /** @param {string} instance */
    const close = (instance) => {
        opened.delete(instance);
        asked.delete(instance);
        latestPicture.delete(instance);
    };

    // The picture of the view is now `src` (its Dash `src` changed): `layers` (bottom first) are drawn over it, and the controls
    // show where it is, and are told again when it has loaded. The view is kept mounted while it is closed, so its picture and
    // its layer element are there already when it opens.
    /**
     * @param {string} instance
     * @param {string} src
     * @param {DrawnLayer[]} layers
     */
    const drawLayers = (instance, src, layers) => {
        const viewer = viewerOf(instance);
        const layer = /** @type {HTMLElement | null | undefined} */ (
            viewer?.querySelector(".dl-image-series-overlay")
        );
        if (!viewer || !layer) {
            return;
        }
        window.dlLayerLegend.show(layer, pictureOf(viewer), src, layers);
        apply(viewer);
        pictureOf(viewer).addEventListener("load", () => apply(viewer), { once: true });
    };

    // The step the view has asked the chart's slider for, by instance, and whether a move of it is cooling down. A move goes at
    // once, so a click is not kept waiting; those that come while it cools (a drag along the timeline, a key held down) are
    // not sent each, only the latest, when it has: the slider is the whole chart's, and every move of it draws every thumbnail.
    /** @type {Map<string, { step: number, sent: number | null, timer: ReturnType<typeof setTimeout> | null }>} */
    const asked = new Map();
    /**
     * @param {string} instance
     * @param {number} step
     */
    const askForStep = (instance, step) => {
        const ask = asked.get(instance) ?? { step, sent: null, timer: null };
        asked.set(instance, ask);
        ask.step = step;
        if (ask.timer) {
            return;
        }
        const send = () => {
            ask.timer = null;
            if (ask.step !== ask.sent) {
                ask.sent = ask.step;
                // The chart's step slider (`_step_slider.py`'s `step_slider`, under the image chart's name).
                window.dash_clientside.set_props(
                    { type: "dl-step-slider", chart: "image", instance },
                    { value: ask.step },
                );
                ask.timer = setTimeout(send, STEP_INTERVAL_MS);
            }
        };
        send();
    };

    // Moves the open view along the chart's steps or runs the way its slider and pager do: by setting them, so the thumbnails
    // follow and the view answers to them like anything else that moves them.
    /**
     * @param {string} instance
     * @param {"steps" | "runs"} along
     * @param {number} by
     */
    const moveAlong = (instance, along, by) => {
        const now = opened.get(instance);
        if (!now) {
            return;
        }
        if (along === "runs") {
            const runs = Object.keys(now.data.per_run_steps);
            const next = runs[clamp(runs.indexOf(now.run) + by, 0, runs.length - 1)];
            window.dash_clientside.set_props({ type: "image-series-modal-run", instance }, { data: next });
        } else {
            // From the step last asked for, which the slider may not have reached yet: a key held down, or a button clicked
            // quickly, moves on from where it is going, not from where it was.
            const steps = stepsOf(now.data);
            const from = asked.get(instance)?.step ?? now.step;
            askForStep(instance, steps[clamp(steps.indexOf(from) + by, 0, steps.length - 1)]);
        }
    };

    /** @type {Record<string, { along: "steps" | "runs", by: number } | undefined>} */
    const MOVES = {
        ArrowLeft: { along: "steps", by: -1 },
        ArrowRight: { along: "steps", by: 1 },
        ArrowUp: { along: "runs", by: -1 },
        ArrowDown: { along: "runs", by: 1 },
    };
    document.addEventListener("keydown", (event) => {
        const move = MOVES[event.key];
        const instance = [...opened.keys()].pop();
        if (
            !move ||
            !instance ||
            event.altKey ||
            event.ctrlKey ||
            event.metaKey ||
            closest(event.target, "input")
        ) {
            return;
        }
        event.preventDefault();
        moveAlong(instance, move.along, move.by);
    });

    // The buttons on either side of the picture step it back and forward.
    document.addEventListener("click", (event) => {
        const button = closest(event.target, ".dl-view-nav");
        const instance = closest(button, VIEWER)?.dataset.dlInstance;
        if (button && instance) {
            moveAlong(instance, "steps", button.classList.contains("dl-view-prev") ? -1 : 1);
        }
    });

    // Dragging the timeline goes to the step under the hand.
    document.addEventListener("input", (event) => {
        const range = /** @type {HTMLInputElement | null} */ (closest(event.target, ".dl-timeline-slider"));
        const timeline = closest(range, ".dl-view-timeline");
        const instance = timeline?.dataset.dlInstance;
        const now = instance && opened.get(instance);
        if (range && timeline && instance && now) {
            const step = stepsOf(now.data)[Number(range.value)];
            // The label follows the hand at once; the picture follows as the chart does.
            part(timeline, ".dl-timeline-label").textContent = `${now.data.x_axis} ${step}`;
            askForStep(instance, step);
        }
    });

    // The pointer's place in a viewer, in the viewer's own pixels.
    /**
     * @param {Element} viewer
     * @param {MouseEvent} event
     * @returns {[number, number]}
     */
    const within = (viewer, { clientX, clientY }) => {
        const box = viewer.getBoundingClientRect();
        return [clientX - box.left, clientY - box.top];
    };

    // Scroll to zoom towards the pointer. A Ctrl-wheel is a pinch on a trackpad, which would zoom the whole page.
    document.addEventListener(
        "wheel",
        (event) => {
            const viewer = closest(event.target, VIEWER);
            if (!viewer || closest(event.target, SHELF)) {
                return;
            }
            event.preventDefault();
            const lines = event.deltaMode === 1 ? 16 : 1;
            const rate = event.ctrlKey ? PINCH_ZOOM : WHEEL_ZOOM;
            zoomTo(
                viewer,
                viewOf(viewer).scale * Math.exp(-event.deltaY * lines * rate),
                ...within(viewer, event),
            );
        },
        { passive: false },
    );

    // Drag to pan.
    /** @type {{ viewer: Element, id: number, from: [number, number], x: number, y: number, moved: boolean } | null} */
    let drag = null;
    document.addEventListener("pointerdown", (event) => {
        const viewer = closest(event.target, VIEWER);
        if (!viewer || event.button !== 0 || closest(event.target, SHELF)) {
            return;
        }
        const { x, y } = viewOf(viewer);
        drag = { viewer, id: event.pointerId, from: [event.clientX, event.clientY], x, y, moved: false };
        viewer.setPointerCapture(event.pointerId);
    });
    document.addEventListener("pointermove", (event) => {
        const held = drag;
        if (held?.id !== event.pointerId) {
            return;
        }
        const [dx, dy] = [event.clientX - held.from[0], event.clientY - held.from[1]];
        if (!held.moved && Math.hypot(dx, dy) < DRAG_PX) {
            return;
        }
        held.moved = true;
        held.viewer.setAttribute("data-dl-panning", "");
        Object.assign(viewOf(held.viewer), { x: held.x + dx, y: held.y + dy });
        apply(held.viewer);
    });
    /** @param {PointerEvent} event */
    const endDrag = (event) => {
        if (drag?.id !== event.pointerId) {
            return;
        }
        drag.viewer.removeAttribute("data-dl-panning");
        if (drag.moved) {
            // Letting go of a pan is not a click: it must not reach the modal, which closes on one outside its content.
            /** @param {Event} click */
            const swallow = (click) => click.stopPropagation();
            window.addEventListener("click", swallow, { capture: true, once: true });
            setTimeout(() => window.removeEventListener("click", swallow, { capture: true }), 0);
        }
        drag = null;
    };
    document.addEventListener("pointerup", endDrag);
    document.addEventListener("pointercancel", endDrag);

    // The picture is not dragged as a file would be.
    document.addEventListener("dragstart", (event) => {
        if (closest(event.target, VIEWER)) {
            event.preventDefault();
        }
    });

    document.addEventListener("dblclick", (event) => {
        const viewer = closest(event.target, VIEWER);
        if (viewer && !closest(event.target, SHELF)) {
            fit(viewer);
        }
    });

    // The controls.
    document.addEventListener("input", (event) => {
        const slider = /** @type {HTMLInputElement | null} */ (
            closest(event.target, `${VIEWER} .dl-zoom-slider`)
        );
        const viewer = closest(slider, VIEWER);
        const geo = viewer && geometry(viewer);
        if (slider && viewer && geo) {
            zoomTo(
                viewer,
                geo.minScale * (geo.maxScale / geo.minScale) ** (Number(slider.value) / SLIDER_STEPS),
            );
        }
    });
    document.addEventListener("click", (event) => {
        const target = closest(event.target, ".dl-zoom-controls button");
        const viewer = closest(target, VIEWER);
        if (!target || !viewer) {
            return;
        }
        if (target.classList.contains("dl-zoom-fit")) {
            fit(viewer);
        } else {
            zoomTo(viewer, 1 / (geometry(viewer)?.base ?? 1));
        }
    });
    // A slider that keeps the focus after a drag would take the arrow keys that move through the steps.
    document.addEventListener("pointerup", (event) =>
        closest(event.target, ".dl-zoom-slider, .dl-timeline-slider")?.blur(),
    );

    // Downloading the picture on show as a PNG, drawn onto a canvas: the picture, each layer that is shown over it as it is
    // on screen, and the legend of what they hold. The viewer chooses how big: the picture's own size, or magnified by 2, 4
    // or 8 (a whole number, so its pixels stay as sharp as on screen and a label or an outline can be read), or its longest
    // side at a number of pixels they type (whatever that makes of the scale), or the view itself: the area that is zoomed
    // and panned to, at the screen's resolution.
    const SVG_NS = "http://www.w3.org/2000/svg";
    // The largest a canvas is made, along a side and in pixels: browsers stop drawing on one beyond that.
    const MAX_CANVAS_SIDE = 16384;
    const MAX_CANVAS_PIXELS = 1e8;
    const VIEW_CHOICE = "view";
    const FIT_CHOICE = "fit";

    /**
     * @param {string} src
     * @returns {Promise<HTMLImageElement>}
     */
    const loaded = (src) =>
        new Promise((resolve, reject) => {
            const img = new Image();
            img.onload = () => resolve(img);
            img.onerror = () => reject(new Error(`could not load ${src.slice(0, 80)}`));
            img.src = src;
        });

    // A blob (a mask's picture) as a data URL: a drawing loaded as an image cannot reach out to the page's blobs.
    /**
     * @param {string} blobUrl
     * @returns {Promise<string>}
     */
    const asDataUrl = async (blobUrl) => {
        const blob = await (await fetch(blobUrl)).blob();
        return new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result));
            reader.onerror = () => reject(reader.error);
            reader.readAsDataURL(blob);
        });
    };

    // The shapes of a layer over `area` of the picture ([left, top, width, height], in the picture's pixels), drawn onto the
    // canvas at `at`, `extent` pixels across. They are scaled with the picture, but an outline is a fixed number of screen
    // pixels wide (`non-scaling-stroke`): it is widened by `outline`, the canvas pixels to a screen pixel.
    /**
     * @param {CanvasRenderingContext2D} context
     * @param {SVGElement} svg
     * @param {{ area: number[], at: number[], extent: number[], outline: number }} placing
     */
    const drawShapes = async (context, svg, { area, at, extent, outline }) => {
        const copy = /** @type {SVGElement} */ (svg.cloneNode(true));
        copy.setAttribute("xmlns", SVG_NS);
        copy.setAttribute("viewBox", area.join(" "));
        copy.setAttribute("width", String(extent[0]));
        copy.setAttribute("height", String(extent[1]));
        copy.setAttribute("font-family", "sans-serif");
        for (const shape of copy.querySelectorAll("[vector-effect]")) {
            shape.setAttribute("stroke-width", String(Number(shape.getAttribute("stroke-width")) * outline));
        }
        for (const image of /** @type {NodeListOf<SVGImageElement>} */ (copy.querySelectorAll("image"))) {
            // A mask whose picture has not been encoded yet is left out.
            const href = image.getAttribute("href");
            if (href) {
                image.setAttribute("href", await asDataUrl(href));
                image.style.imageRendering = "pixelated"; // magnified in blocks, as on screen
            } else {
                image.remove();
            }
        }
        const markup = new XMLSerializer().serializeToString(copy);
        const url = URL.createObjectURL(new Blob([markup], { type: "image/svg+xml" }));
        try {
            context.drawImage(await loaded(url), at[0], at[1], extent[0], extent[1]);
        } finally {
            URL.revokeObjectURL(url);
        }
    };

    // What the legend says, for the layers that are shown: each one's name and what it holds, in their colors.
    /**
     * A layer as the downloaded picture's legend says it: its name, and the classes it holds.
     * @typedef {{ name: string, classes: LayerClass[] }} LegendLayer
     */

    /**
     * @param {Element} viewer
     * @returns {LegendLayer[]}
     */
    const legendOf = (viewer) =>
        [.../** @type {NodeListOf<HTMLElement>} */ (viewer.querySelectorAll(".dl-layer-row"))].flatMap(
            (row) => {
                const key = CSS.escape(row.dataset.dlLayer ?? "");
                const holder = /** @type {HTMLElement | null} */ (
                    viewer.querySelector(`.dl-image-series-layer[data-dl-layer="${key}"]`)
                );
                if (!holder || holder.hidden || holder.hasAttribute("data-dl-failed")) {
                    return [];
                }
                const classes = [...row.querySelectorAll(".dl-class")].map((entry) => ({
                    label: entry.textContent ?? "",
                    color: part(entry, ".dl-class-swatch").style.background,
                }));
                return [{ name: part(row, ".dl-layer-name").textContent ?? "", classes }];
            },
        );

    // Draws the legend in the canvas's top-left corner, as it is over the picture: a panel with a line for each layer, its name
    // and then what it holds, wrapping when a line is full. Sized by the canvas so it reads at any size, but never so big
    // that it hides much of the picture: it shrinks until it takes no more than this much of its width and height.
    const LEGEND_SHARE = [0.4, 0.5];
    /**
     * @param {CanvasRenderingContext2D} context
     * @param {LegendLayer[]} layers
     * @param {number} unit
     * @param {number} room
     */
    const laidOut = (context, layers, unit, room) => {
        const [pad, gap, swatch] = [unit * 0.7, unit * 0.9, unit * 0.8];
        /**
         * @param {string} text
         * @param {number} weight
         */
        const measure = (text, weight) => {
            context.font = `${weight} ${unit}px sans-serif`;
            return context.measureText(text).width;
        };
        /**
         * The entries as lines of {x, text, weight, color} (a color for an entry that has a swatch).
         * @type {{ x: number, text: string, weight: number, color?: string }[][]}
         */
        const lines = [];
        for (const { name, classes } of layers) {
            /** @type {(typeof lines)[number]} */
            let line = [{ x: 0, text: name, weight: 700 }];
            let x = measure(name, 700) + gap;
            for (const { label, color } of classes) {
                const wide = swatch + unit * 0.4 + measure(label, 400);
                if (x > 0 && x + wide > room - 2 * pad) {
                    lines.push(line);
                    [line, x] = [[], 0];
                }
                line.push({ x, text: label, weight: 400, color });
                x += wide + gap;
            }
            lines.push(line);
        }
        const rowHeight = unit * 1.45;
        const across = Math.max(
            ...lines.flat().map((e) => e.x + measure(e.text, e.weight) + (e.color ? swatch + unit * 0.4 : 0)),
        );
        return {
            lines,
            pad,
            swatch,
            rowHeight,
            w: across + 2 * pad,
            h: lines.length * rowHeight + 2 * pad - (rowHeight - unit),
        };
    };

    /**
     * @param {CanvasRenderingContext2D} context
     * @param {LegendLayer[]} layers
     * @param {number[]} size
     */
    const drawLegend = (context, layers, [width, height]) => {
        if (!layers.length) {
            return;
        }
        let unit = Math.max(4, Math.round(Math.min(width, height) / 50));
        let legend = laidOut(context, layers, unit, width * LEGEND_SHARE[0]);
        while (unit > 4 && (legend.w > width * LEGEND_SHARE[0] || legend.h > height * LEGEND_SHARE[1])) {
            unit = Math.max(4, Math.floor(unit * 0.85));
            legend = laidOut(context, layers, unit, width * LEGEND_SHARE[0]);
        }
        const [x0, y0] = [unit * 0.6, unit * 0.6];
        context.globalAlpha = 1;
        context.fillStyle = "rgb(18 18 24 / 0.78)";
        context.strokeStyle = "rgb(255 255 255 / 0.25)";
        context.lineWidth = Math.max(1, unit / 12);
        context.beginPath();
        context.roundRect(x0, y0, legend.w, legend.h, unit * 0.6);
        context.fill();
        context.stroke();
        context.textBaseline = "middle";
        legend.lines.forEach((line, row) => {
            const middle = y0 + legend.pad + row * legend.rowHeight + unit / 2;
            for (const { x, text, weight, color } of line) {
                let at = x0 + legend.pad + x;
                if (color) {
                    context.fillStyle = color;
                    context.fillRect(at, middle - legend.swatch / 2, legend.swatch, legend.swatch);
                    context.strokeRect(at, middle - legend.swatch / 2, legend.swatch, legend.swatch);
                    at += legend.swatch + unit * 0.4;
                }
                context.font = `${weight} ${unit}px sans-serif`;
                context.fillStyle = "#f2f2f5";
                context.fillText(text, at, middle);
            }
        });
    };

    // `choice` is "view", "fit" (to the number of pixels typed beside it), or the number of times the picture's own size.
    /**
     * @param {string} instance
     * @param {string} choice
     */
    const download = async (instance, choice) => {
        const viewer = viewerOf(instance);
        const geo = viewer && geometry(viewer);
        if (!viewer || !geo) {
            return;
        }
        const picture = pictureOf(viewer);
        const pixels = /** @type {HTMLInputElement} */ (
            part(
                document,
                `.dl-view-title[data-dl-instance="${CSS.escape(instance)}"] .dl-view-download-pixels`,
            )
        );
        // The field only takes whole numbers of one or more, so what it can be without is an empty one: back to it.
        if (choice === FIT_CHOICE && !(Number(pixels.value) >= 1)) {
            pixels.focus();
            return;
        }
        const [natural, view] = [[picture.naturalWidth, picture.naturalHeight], viewOf(viewer)];
        // Where the picture goes on the canvas: a picture pixel (x, y) at `origin + k * (x, y)`.
        const boxed = [(geo.width - natural[0] * geo.base) / 2, (geo.height - natural[1] * geo.base) / 2];
        /** @type {[number, number[], number[], number]} */
        let [k, origin, size, outline] = [0, [0, 0], [0, 0], 1];
        if (choice === VIEW_CHOICE) {
            const dpr = window.devicePixelRatio || 1;
            k = geo.base * view.scale * dpr;
            origin = [(boxed[0] * view.scale + view.x) * dpr, (boxed[1] * view.scale + view.y) * dpr];
            size = [Math.round(geo.width * dpr), Math.round(geo.height * dpr)];
            outline = dpr;
        } else {
            const long = Math.max(...natural);
            const largest = Math.min(
                MAX_CANVAS_SIDE / long,
                Math.sqrt(MAX_CANVAS_PIXELS / (natural[0] * natural[1])),
            );
            if (choice === FIT_CHOICE) {
                // The longest side is the number of pixels asked for (or the most a canvas can be), the other in proportion.
                k = Math.max(1, Math.round(Math.min(Number(pixels.value), largest * long))) / long;
            } else {
                k = Math.max(1, Math.floor(Math.min(Number(choice), largest)));
            }
            size = natural.map((side) => Math.max(1, Math.round(side * k)));
            outline = k / geo.base;
        }
        const canvas = document.createElement("canvas");
        [canvas.width, canvas.height] = size;
        const context = canvas.getContext("2d");
        if (!context) {
            throw new Error("the browser has no 2D canvas to draw the picture on");
        }
        // Blocks when a picture is magnified, so a mask's pixels stay as they are; smoothed when it is shrunk, or it aliases.
        context.imageSmoothingEnabled = k < 1;
        context.imageSmoothingQuality = "high";
        // The part of the picture that is on the canvas, in its own pixels: all of it, or what the view shows.
        const left = Math.max(0, -origin[0] / k);
        const top = Math.max(0, -origin[1] / k);
        const right = Math.min(natural[0], (size[0] - origin[0]) / k);
        const bottom = Math.min(natural[1], (size[1] - origin[1]) / k);
        if (right > left && bottom > top) {
            const at = [origin[0] + left * k, origin[1] + top * k];
            const extent = [(right - left) * k, (bottom - top) * k];
            context.drawImage(
                picture,
                left,
                top,
                right - left,
                bottom - top,
                at[0],
                at[1],
                extent[0],
                extent[1],
            );
            for (const holder of /** @type {NodeListOf<HTMLElement>} */ (
                viewer.querySelectorAll(".dl-image-series-layer:not([hidden])")
            )) {
                context.globalAlpha = Number(holder.style.opacity || 1);
                const layer = /** @type {HTMLImageElement | null} */ (holder.querySelector(":scope > img"));
                const shapes = /** @type {SVGElement | null} */ (holder.querySelector(":scope > svg"));
                if (layer?.naturalWidth) {
                    // A layer that is a picture is fitted to the view's box as the picture is: its place in the box, less where
                    // the picture is in it, is its place in the picture.
                    const fitted = Math.min(geo.width / layer.naturalWidth, geo.height / layer.naturalHeight);
                    const [w, h] = [layer.naturalWidth * fitted, layer.naturalHeight * fitted];
                    const to = k / geo.base; // canvas pixels to a pixel of the view's box
                    context.drawImage(
                        layer,
                        origin[0] + ((geo.width - w) / 2 - boxed[0]) * to,
                        origin[1] + ((geo.height - h) / 2 - boxed[1]) * to,
                        w * to,
                        h * to,
                    );
                } else if (shapes) {
                    await drawShapes(context, shapes, {
                        area: [left, top, right - left, bottom - top],
                        at,
                        extent,
                        outline,
                    });
                }
            }
        }
        context.globalAlpha = 1;
        drawLegend(context, legendOf(viewer), size);
        const title = partOf(instance, "dl-view-title");
        /** @type {Record<string, string | undefined>} */
        const sizeNames = { [VIEW_CHOICE]: "view", [FIT_CHOICE]: `${Math.max(...size)}px` };
        const name = [
            ...["dl-view-chart", "dl-view-run", "dl-view-step"].map(
                (className) => part(title, `.${className}`).textContent,
            ),
            sizeNames[choice] ?? `${k}x`,
        ]
            .join("_")
            .replace(/[^\w.-]+/g, "_");
        /** @type {Blob | null} */
        const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
        if (!blob) {
            throw new Error("the browser could not make a picture that large: try a smaller size");
        }
        const link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = `${name}.png`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    };

    // Pointing at "Download" offers the sizes (see the CSS); a click on one downloads at it, and Enter in the pixels' field
    // downloads at those.
    /**
     * @param {HTMLElement | null} title
     * @param {string} choice
     */
    const downloadAt = (title, choice) =>
        download(title?.dataset.dlInstance ?? "", choice).catch((error) => {
            // Said where it was asked for, not only in the console: a click that does nothing reads as a broken button.
            console.error("image viewer: the picture could not be downloaded:", error);
            window.alert(`The picture could not be downloaded: ${error.message}`);
        });
    document.addEventListener("click", (event) => {
        const choice = closest(event.target, ".dl-view-download [data-dl-download]");
        if (choice) {
            downloadAt(closest(choice, ".dl-view-title"), choice.dataset.dlDownload ?? "");
        }
    });
    document.addEventListener("keydown", (event) => {
        const pixels = event.key === "Enter" && closest(event.target, ".dl-view-download-pixels");
        if (pixels) {
            downloadAt(closest(pixels, ".dl-view-title"), FIT_CHOICE);
        }
    });

    return { stepOf, open, show, close, drawLayers };
})();
