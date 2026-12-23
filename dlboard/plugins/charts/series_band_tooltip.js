// A series band's tooltip, its cursor's line and the line it brings out (`_band_figure.py`), in place of Plotly's hover.
// Plotly's would label every trace at its own height, far from the cursor, and say everything about every line; this
// card follows the cursor and is the line chart's (`_chart_tooltip.css`): the step under the cursor, each line's value
// there, and for the line nearest the cursor how many metrics (or samples) it spreads, its quartiles and which metrics are at its
// extremes. That line is brought out: its bands filled, the other lines faded.
// What it reads is the figure's `layout.meta` (`SeriesBandHover`), and where the cursor is in the data is read off the
// plot's area (Plotly's `.nsewdrag`) and its axes' ranges, which Plotly writes back to the layout as it draws.
/**
 * A Plotly graph's element, as far as this reads it: what it was drawn from.
 * @typedef {HTMLElement & {
 *     data: { fillcolor?: string }[],
 *     layout: { meta?: SeriesBandHover, xaxis: { range: [number, number] }, yaxis: { range: [number, number] } },
 * }} BandGraph
 * A line's statistics at the step it is read at.
 * @typedef {{
 *     index: number,
 *     label: string,
 *     color: string,
 *     dash: string,
 *     step: number,
 *     count: number,
 *     minimum: number,
 *     p25: number,
 *     center: number,
 *     p75: number,
 *     maximum: number,
 *     beside: number | null,
 *     minimumKey: string,
 *     maximumKey: string,
 * }} BandRow
 * What the tooltip says: the step it is at, the lines there highest first (`more` past the rows it has room for), and
 * the line nearest the cursor, if any line is there.
 * @typedef {{ step: number, rows: BandRow[], more: number, focus: BandRow | null }} BandReadout
 */
window.dlSeriesBand = (() => {
    // More rows than this and the tooltip outgrows the chart it describes, as the line chart's (`line_chart_tooltip.js`).
    const MAX_ROWS = 10;
    // How opaque the other lines are, while one is brought out.
    const FADED = 0.2;
    // The card's parts and where it goes, as every chart's own tooltip has them (`_chart_tooltip.js`).
    const { element, format, place, swatch } = window.dlChartTooltip;

    /**
     * The index of the step of `steps` (in order) nearest `x`: the earlier of two as near.
     * @param {number[]} steps
     * @param {number} x
     */
    const nearest = (steps, x) =>
        steps.reduce(
            (best, step, index) => (Math.abs(step - x) < Math.abs(steps[best] - x) ? index : best),
            0,
        );

    /**
     * What the tooltip says with the cursor at step `x` and value `y`.
     *
     * The step is the nearest any line was read at, and each line is read at its own nearest step to it, if it is
     * within the line's steps: a run that ended earlier says nothing past its end. The line nearest the cursor is the
     * one whose quartiles it is nearest, then whose line: inside the band of one, it is that one.
     * @param {SeriesBandHover} hover
     * @param {number} x
     * @param {number} y
     * @returns {BandReadout}
     */
    const readout = (hover, x, y) => {
        const every = [...new Set(hover.lines.flatMap((line) => line.steps))].sort((a, b) => a - b);
        const step = every[nearest(every, x)];
        /** @type {BandRow[]} */
        const here = hover.lines.flatMap((line, index) => {
            const at = nearest(line.steps, step);
            return step < line.steps[0] || step > line.steps[line.steps.length - 1]
                ? []
                : [
                      {
                          index,
                          label: line.label,
                          color: line.color,
                          dash: line.dash,
                          step: line.steps[at],
                          count: line.count[at],
                          minimum: line.minimum[at],
                          p25: line.p25[at],
                          center: line.center[at],
                          p75: line.p75[at],
                          maximum: line.maximum[at],
                          beside: line.beside ? line.beside[at] : null,
                          minimumKey: line.minimum_key[at],
                          maximumKey: line.maximum_key[at],
                      },
                  ];
        });
        /** @param {BandRow} row */
        const outside = (row) => Math.max(row.p25 - y, y - row.p75, 0);
        const focus = here.reduce(
            (/** @type {BandRow | null} */ best, row) =>
                best === null ||
                outside(row) < outside(best) ||
                (outside(row) === outside(best) && Math.abs(row.center - y) < Math.abs(best.center - y))
                    ? row
                    : best,
            null,
        );
        const rows = [...here].sort((a, b) => b.center - a.center);
        return { step, rows: rows.slice(0, MAX_ROWS), more: Math.max(rows.length - MAX_ROWS, 0), focus };
    };

    /**
     * The tooltip's card for what `said` says.
     * @param {SeriesBandHover} hover
     * @param {BandReadout} said
     */
    const card = ({ title, spread_of }, said) => {
        const { focus } = said;
        const detail = focus
            ? [
                  element(
                      "div",
                      "dl-series-band-detail",
                      element("span", "dl-series-band-detail-title", `${focus.label || title}`),
                      element(
                          "span",
                          "dl-series-band-detail-count",
                          `${focus.count.toLocaleString()} ${spread_of}`,
                      ),
                      ...[
                          ["max", format(focus.maximum), focus.maximumKey],
                          ["25–75%", `${format(focus.p25)}–${format(focus.p75)}`, ""],
                          ["min", format(focus.minimum), focus.minimumKey],
                          ...(focus.beside === null
                              ? []
                              : [[spread_of === "samples" ? "median" : "mean", format(focus.beside), ""]]),
                      ].flatMap(([term, value, key]) => [
                          element("span", "dl-chart-tooltip-axis", term),
                          element("span", "dl-chart-tooltip-value", value),
                          element("span", "dl-series-band-detail-key", key),
                      ]),
                  ),
              ]
            : [];
        return element(
            "div",
            "dl-chart-tooltip dl-chart-tooltip-floating dl-series-band-tooltip",
            element("div", "dl-chart-tooltip-title", title),
            element(
                "div",
                "dl-chart-tooltip-header",
                element("span", "dl-chart-tooltip-axis", "step"),
                element("span", "dl-chart-tooltip-x", said.step.toLocaleString()),
            ),
            ...said.rows.map((row) =>
                element(
                    "div",
                    `dl-chart-tooltip-row${row.index === focus?.index ? " dl-series-band-focused" : ""}`,
                    swatch(row.color, row.dash),
                    element(
                        "span",
                        "dl-chart-tooltip-label",
                        element("span", "dl-chart-tooltip-name", row.label || title),
                        ...(row.step === said.step
                            ? []
                            : [element("span", "dl-chart-tooltip-source", `@ ${row.step.toLocaleString()}`)]),
                    ),
                    element("span", "dl-chart-tooltip-value", format(row.center)),
                ),
            ),
            ...(said.more > 0 ? [element("div", "dl-chart-tooltip-more", `+${said.more} more`)] : []),
            ...detail,
        );
    };

    /**
     * Each trace's fill color and opacity with line `focus` brought out (none: every line as it was drawn).
     *
     * Its bands are filled, the others' emptied and their lines faded. A band is shown by its fill color, which Plotly
     * applies, not its trace's opacity, which Plotly does not apply to a fill.
     * @param {BandGraph} graph
     * @param {SeriesBandHover} hover
     * @param {number | null} focus
     */
    const styled = (graph, hover, focus) => {
        /**
         * A resolved theme color (`plotly_colors.js`'s `rgb(...)`) at `opacity`.
         * @param {string} color
         * @param {number} opacity
         */
        const tint = (color, opacity) => color.replace(/^rgb\((.*)\)$/, `rgba($1, ${opacity})`);
        const fillcolor = graph.data.map((trace) => trace.fillcolor);
        const opacity = graph.data.map(() => 1);
        hover.lines.forEach((line, index) => {
            const brought = index === focus;
            const [outer, inner] = brought
                ? [hover.fill_opacity, 2 * hover.fill_opacity]
                : focus === null
                  ? [hover.outer_at_rest, hover.inner_at_rest]
                  : [0, 0];
            fillcolor[line.outer] = tint(line.color, outer);
            fillcolor[line.inner] = tint(line.color, inner);
            for (const trace of line.strokes) {
                opacity[trace] = focus === null || brought ? 1 : FADED;
            }
        });
        return { fillcolor, opacity };
    };

    /**
     * Draw `graph` with line `focus` brought out: a lone line is always drawn whole.
     * @param {BandGraph} graph
     * @param {SeriesBandHover} hover
     * @param {number | null} focus
     */
    const restyle = (graph, hover, focus) => {
        if (hover.lines.length > 1) {
            window.Plotly?.restyle(graph, styled(graph, hover, focus));
        }
    };

    /** @type {HTMLElement | undefined} */
    let tip;
    const cursor = element("div", "dl-series-band-cursor");
    /** @type {{ graph: BandGraph, hover: SeriesBandHover, focus: number | null } | null} */
    let brought = null;

    /**
     * Bring out line `focus` of `graph`, if it is not already, putting back any other graph's.
     * @param {BandGraph} graph
     * @param {SeriesBandHover} hover
     * @param {number | null} focus
     */
    const bringOut = (graph, hover, focus) => {
        if (brought?.graph === graph && brought.focus === focus) {
            return;
        }
        if (brought && brought.graph !== graph) {
            restyle(brought.graph, brought.hover, null);
        }
        restyle(graph, hover, focus);
        brought = { graph, hover, focus };
    };

    const hide = () => {
        // Forgotten as well as removed: a card off the page can't be replaced by the next, which would never show.
        tip?.remove();
        tip = undefined;
        cursor.remove();
        if (brought) {
            restyle(brought.graph, brought.hover, null);
            brought = null;
        }
    };

    /** @param {PointerEvent} event */
    const follow = (event) => {
        const graph = /** @type {BandGraph | null} */ (
            window.dlDom.closest(event.target, ".dl-series-band .js-plotly-plot")
        );
        const hover = graph?.layout?.meta;
        const area = graph?.querySelector(".nsewdrag")?.getBoundingClientRect();
        const wrapper = graph?.closest(".dl-series-band");
        if (
            !graph ||
            !hover ||
            !area ||
            !wrapper ||
            event.clientX < area.left ||
            event.clientX > area.right ||
            event.clientY < area.top ||
            event.clientY > area.bottom
        ) {
            hide();
            return;
        }
        const [x0, x1] = graph.layout.xaxis.range;
        const [y0, y1] = graph.layout.yaxis.range;
        const said = readout(
            hover,
            x0 + ((x1 - x0) * (event.clientX - area.left)) / area.width,
            y0 + ((y1 - y0) * (area.bottom - event.clientY)) / area.height,
        );
        bringOut(graph, hover, said.focus?.index ?? null);

        const shown = card(hover, said);
        if (tip) {
            tip.replaceWith(shown);
        } else {
            document.body.append(shown);
        }
        tip = shown;
        place(shown, event.clientX, event.clientY, hover.offset);

        const origin = wrapper.getBoundingClientRect();
        cursor.style.left = `${area.left - origin.left + ((said.step - x0) / (x1 - x0)) * area.width}px`;
        cursor.style.top = `${area.top - origin.top}px`;
        cursor.style.height = `${area.height}px`;
        if (cursor.parentElement !== wrapper) {
            wrapper.append(cursor);
        }
    };

    document.addEventListener("pointermove", follow, { passive: true });
    document.documentElement.addEventListener("pointerleave", hide);
    // A scroll moves the chart from under a tooltip fixed in the window.
    document.addEventListener("scroll", hide, { capture: true, passive: true });
    return { card, readout };
})();
