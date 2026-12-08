// A line chart's hover (`line_chart.py`): Plotly's own is off (`hovermode: false`), and this draws one instead, from the
// `LineHover` the figure carries as its `layout.meta`. Where the pointer is over a line chart's plot, it lists every run
// at the logged x nearest the pointer, each by its *nearest* logged value there (runs routinely log at different x's,
// so going by exact matches runs would pop in and out as the pointer moves), highest first, saying where a value was
// logged when that is not the hovered x. A run is listed only within the range it logged over: one that stopped early
// is not shown at its last value out to the longest run's end. It draws a cursor at that x, as does every line chart of
// its sync group along the same x axis (`LineHover.sync`: a panel that syncs its charts).
(() => {
    // More rows than this and the tooltip outgrows the chart it describes; the rest are summarized.
    const MAX_ROWS = 10;
    // How far, in pixels, the tooltip is drawn from the pointer, so it does not cover the spot being read.
    const OFFSET = 30;
    // The least room, in pixels, the tooltip keeps from the window's edge.
    const EDGE = 4;

    /** @type {HTMLElement | undefined} */
    let tooltip;
    /** Each graph's cursor, made when it is first hovered along. @type {WeakMap<PlotlyGraph, HTMLElement>} */
    const cursors = new WeakMap();
    /** The cursors drawn, to take away when the pointer leaves. @type {Set<HTMLElement>} */
    const shown = new Set();
    /** Each trace's x values where its axis places them, by its `x` (a new figure has new ones). @type {WeakMap<object, number[]>} */
    const placed = new WeakMap();

    /** @param {number} totalSeconds */
    const duration = (totalSeconds) => {
        const sign = totalSeconds < 0 ? "-" : "";
        const seconds = Math.abs(Math.round(totalSeconds));
        const hours = Math.floor(seconds / 3600);
        const minutes = Math.floor((seconds % 3600) / 60);
        /** @param {number} n */
        const pad = (n) => String(n).padStart(2, "0");
        return hours > 0
            ? `${sign}${hours}:${pad(minutes)}:${pad(seconds % 60)}`
            : `${sign}${minutes}:${pad(seconds % 60)}`;
    };

    // Five significant digits reads well for losses and accuracies alike; very large or very small magnitudes switch to
    // exponent form rather than growing a long run of zeros.
    /** @param {unknown} value */
    const formatValue = (value) => {
        if (typeof value !== "number" || !Number.isFinite(value)) {
            return String(value);
        }
        const magnitude = Math.abs(value);
        if (magnitude !== 0 && (magnitude < 1e-4 || magnitude >= 1e7)) {
            return value.toExponential(3);
        }
        return value.toLocaleString(undefined, { maximumSignificantDigits: 5 });
    };

    /**
     * An x value as the axis means it: a date as one, a "time" axis' value as the duration it counts.
     * @param {LineHover} hover
     * @param {number | string} x
     */
    const formatX = (hover, x) => {
        switch (hover.x_type) {
            case "date":
                return new Date(x).toLocaleString();
            case "time":
                return duration(Number(x) * hover.seconds_per_x);
            case "number":
                return typeof x === "number" ? x.toLocaleString() : String(x);
            case "category":
                return String(x);
        }
    };

    /**
     * The `LineHover` of a graph that is a line chart of runs, else null.
     * @param {PlotlyGraph} graph
     * @returns {LineHover | null}
     */
    const hoverOf = (graph) => {
        const meta = graph.layout?.meta;
        return meta && typeof meta === "object" && "runs" in meta ? /** @type {LineHover} */ (meta) : null;
    };

    /**
     * Where a trace's x values sit on its graph's axis, as numbers to measure distances with.
     * @param {PlotlyAxis} axis
     * @param {PlotlyTrace} trace
     */
    const positions = (axis, trace) => {
        let found = placed.get(trace.x);
        if (!found) {
            found = trace.x.map((x) => axis.d2l(x));
            placed.set(trace.x, found);
        }
        return found;
    };

    /**
     * The index of the one of `xs` nearest `at`: the earlier of two as near.
     * @param {number[]} xs
     * @param {number} at
     */
    const nearest = (xs, at) => {
        let best = 0;
        for (let i = 1; i < xs.length; i++) {
            if (Math.abs(xs[i] - at) < Math.abs(xs[best] - at)) {
                best = i;
            }
        }
        return best;
    };

    /**
     * The logged x nearest the pointer, on the plot of `graph` the pointer is over: where it sits, and the value.
     * @param {PlotlyGraph} graph
     * @param {PointerEvent} event
     * @returns {{ at: number, x: number | string } | null}
     */
    const hovered = (graph, event) => {
        const { xaxis, yaxis } = graph._fullLayout;
        const box = graph.getBoundingClientRect();
        const px = event.clientX - box.left - xaxis._offset;
        const py = event.clientY - box.top - yaxis._offset;
        if (px < 0 || px > xaxis._length || py < 0 || py > yaxis._length) {
            return null;
        }
        const pointer = xaxis.p2l(px);
        /** @type {{ at: number, x: number | string } | null} */
        let found = null;
        for (const trace of graph.data) {
            const xs = positions(xaxis, trace);
            if (xs.length) {
                const i = nearest(xs, pointer);
                if (!found || Math.abs(xs[i] - pointer) < Math.abs(found.at - pointer)) {
                    found = { at: xs[i], x: trace.x[i] };
                }
            }
        }
        return found;
    };

    /**
     * Each run within whose logged range `at` is: its nearest value there, where that was logged, and, smoothed, what was.
     * @param {PlotlyGraph} graph
     * @param {LineHover} hover
     * @param {number} at
     */
    const runsAt = (graph, hover, at) =>
        graph.data.flatMap((trace, i) => {
            const xs = positions(graph._fullLayout.xaxis, trace);
            if (!xs.length || at < Math.min(...xs) || at > Math.max(...xs)) {
                return [];
            }
            const j = nearest(xs, at);
            const run = hover.runs[i];
            const color = trace.line?.color ?? trace.marker?.color ?? "currentColor";
            return run ? [{ run, color, value: trace.y[j], x: trace.x[j], raw: trace.customdata?.[j] }] : [];
        });

    /**
     * An element of `className`, holding `children`.
     * @param {string} tag
     * @param {string} className
     * @param {(Node | string)[]} children
     */
    const element = (tag, className, ...children) => {
        const made = document.createElement(tag);
        made.className = className;
        made.append(...children);
        return made;
    };

    /**
     * The run's line as the chart draws it, in its color and dash (`series_dash`).
     * @param {string} color
     * @param {string} dasharray
     */
    const swatch = (color, dasharray) => {
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svg.setAttribute("class", "dl-chart-tooltip-swatch");
        svg.setAttribute("viewBox", "0 0 14 4");
        const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
        for (const [name, value] of Object.entries({ x1: 0, y1: 2, x2: 14, y2: 2, "stroke-width": 3 })) {
            line.setAttribute(name, String(value));
        }
        line.setAttribute("stroke", color);
        line.setAttribute("stroke-dasharray", dasharray);
        svg.append(line);
        return svg;
    };

    /**
     * The tooltip's content: the hovered x under its axis name, then a row per run, highest value first, under the chart's
     * title (the full metric name: every value below is a value of it).
     * @param {LineHover} hover
     * @param {number | string} x
     * @param {ReturnType<typeof runsAt>} runs
     */
    const content = (hover, x, runs) => {
        const sorted = [...runs].sort((a, b) => b.value - a.value);
        const rows = sorted
            .slice(0, MAX_ROWS)
            .map(({ run, color, value, x: from, raw }) =>
                element(
                    "div",
                    "dl-chart-tooltip-row",
                    swatch(color, run.dasharray),
                    element(
                        "span",
                        "dl-chart-tooltip-label",
                        element("span", "dl-chart-tooltip-name", run.label),
                        ...(from === x
                            ? []
                            : [element("span", "dl-chart-tooltip-source", `@ ${formatX(hover, from)}`)]),
                    ),
                    element(
                        "span",
                        "dl-chart-tooltip-value",
                        formatValue(value),
                        ...(raw == null
                            ? []
                            : [element("span", "dl-chart-tooltip-raw", ` (${formatValue(raw)})`)]),
                    ),
                ),
            );
        const more = sorted.length - rows.length;
        return [
            element("div", "dl-chart-tooltip-title", hover.title),
            element(
                "div",
                "dl-chart-tooltip-header",
                element("span", "dl-chart-tooltip-axis", hover.x_axis),
                element("span", "dl-chart-tooltip-x", formatX(hover, x)),
            ),
            ...rows,
            ...(more > 0 ? [element("div", "dl-chart-tooltip-more", `+${more} more`)] : []),
        ];
    };

    /**
     * Where a box `size` long goes beside the pointer at `at`, in a window `room` long: after it, else before it, else
     * against the window's far edge.
     * @param {number} at
     * @param {number} size
     * @param {number} room
     */
    const beside = (at, size, room) => {
        if (at + OFFSET + size <= room - EDGE) {
            return at + OFFSET;
        }
        return Math.max(at - OFFSET - size >= EDGE ? at - OFFSET - size : room - EDGE - size, EDGE);
    };

    /**
     * Draw `graph`'s cursor at `at` on its x axis, or take it away where its axis does not reach there.
     * @param {PlotlyGraph} graph
     * @param {number} at
     */
    const cursor = (graph, at) => {
        const { xaxis, yaxis } = graph._fullLayout;
        const px = xaxis.l2p(at);
        const holder = graph.querySelector(".svg-container");
        let line = cursors.get(graph);
        if (!holder || !Number.isFinite(px) || px < 0 || px > xaxis._length) {
            line?.remove();
            return;
        }
        if (!line) {
            line = element("div", "dl-line-cursor");
            cursors.set(graph, line);
        }
        if (line.parentElement !== holder) {
            holder.append(line);
        }
        line.style.left = `${xaxis._offset + px}px`;
        line.style.top = `${yaxis._offset}px`;
        line.style.height = `${yaxis._length}px`;
        shown.add(line);
    };

    const hide = () => {
        tooltip?.remove();
        for (const line of shown) {
            line.remove();
        }
        shown.clear();
    };

    /** @param {PointerEvent} event */
    const follow = (event) => {
        // A drag is a zoom being drawn: nothing is read while it is.
        const graph = event.buttons ? null : window.dlDom.closest(event.target, ".js-plotly-plot");
        const hover = graph && hoverOf(/** @type {PlotlyGraph} */ (graph));
        const point = hover && hovered(/** @type {PlotlyGraph} */ (graph), event);
        hide();
        if (!graph || !hover || !point) {
            return;
        }
        // The hovered x, in seconds where it is a duration: a "time" axis counts in a unit of its own on each chart.
        const value = typeof point.x === "number" ? point.x * hover.seconds_per_x : point.x;
        for (const other of /** @type {NodeListOf<PlotlyGraph>} */ (
            document.querySelectorAll(".js-plotly-plot")
        )) {
            const along = hoverOf(other);
            if (other === graph) {
                cursor(other, point.at);
            } else if (along && hover.sync && along.sync === hover.sync && along.x_type === hover.x_type) {
                const x = typeof value === "number" ? value / along.seconds_per_x : value;
                cursor(other, other._fullLayout.xaxis.d2l(x));
            }
        }
        tooltip ??= element("div", "dl-chart-tooltip dl-line-tooltip");
        tooltip.replaceChildren(
            ...content(hover, point.x, runsAt(/** @type {PlotlyGraph} */ (graph), hover, point.at)),
        );
        document.body.append(tooltip);
        const box = tooltip.getBoundingClientRect();
        tooltip.style.left = `${beside(event.clientX, box.width, window.innerWidth)}px`;
        tooltip.style.top = `${beside(event.clientY, box.height, window.innerHeight)}px`;
    };

    // At most once a frame, from the pointer's latest position.
    /** @type {PointerEvent | null} */
    let pending = null;
    document.addEventListener("pointermove", (event) => {
        if (!pending) {
            requestAnimationFrame(() => {
                if (pending) {
                    follow(pending);
                }
                pending = null;
            });
        }
        pending = event;
    });
    document.addEventListener("pointerout", (event) => {
        if (!event.relatedTarget) {
            pending = null;
            hide();
        }
    });
})();
