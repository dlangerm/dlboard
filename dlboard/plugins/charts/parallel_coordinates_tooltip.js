// Says whose a parallel coordinates line is (`parallel_coordinates.py`). Its lines are colored by the metric, not by run,
// so nothing else on the chart does: the card every chart's tooltip is (`_chart_tooltip.css`) names the run of the line
// under the cursor, after a swatch of the run's color in every other chart, with its value of the metric.
// Plotly picks the line, and says which in its `plotly_hover` (`curveNumber`, the line's index); the run at that index
// is in the figure's `layout.meta` (`ParallelCoordinatesHover`). The card follows the cursor until Plotly says no line is
// under it (`plotly_unhover`), or the cursor leaves the chart.
/**
 * A Plotly graph's element, as far as this reads it: what it was drawn from, and Plotly's events on it.
 * @typedef {HTMLElement & {
 *     layout?: { meta?: ParallelCoordinatesHover },
 *     _ev?: {
 *         prependListener(
 *             event: "plotly_hover" | "plotly_unhover",
 *             handler: (data: { curveNumber: number, points?: unknown[] }) => void,
 *         ): void,
 *     },
 * }} LinesGraph
 */
(() => {
    const { element, format, place, swatch } = window.dlChartTooltip;
    /** The graphs listened to, each once. */
    const heard = new WeakSet();
    /** @type {{ card: HTMLElement, offset: number } | null} */
    let shown = null;
    let cursor = { x: 0, y: 0 };

    const hide = () => {
        shown?.card.remove();
        shown = null;
    };

    /**
     * The card for the line at `index`.
     * @param {ParallelCoordinatesHover} hover
     * @param {number} index
     */
    const show = (hover, index) => {
        hide();
        const run = hover.runs[index];
        if (!run) {
            return;
        }
        const card = element(
            "div",
            "dl-chart-tooltip dl-chart-tooltip-floating dl-parallel-coordinates-tooltip",
            element("div", "dl-chart-tooltip-title", hover.metric),
            element(
                "div",
                "dl-chart-tooltip-row",
                swatch(run.color),
                element("span", "dl-chart-tooltip-label", run.name),
                element("span", "dl-chart-tooltip-value", format(run.value)),
            ),
        );
        document.body.append(card);
        shown = { card, offset: hover.offset };
        place(card, cursor.x, cursor.y, hover.offset);
    };

    /** @param {LinesGraph} graph */
    const listen = (graph) => {
        if (!graph._ev || heard.has(graph)) {
            return; // not drawn yet (Plotly gives a graph its events as it draws it), or already heard
        }
        heard.add(graph);
        // Dash's own listener (its Graph's) reads the event's `points`, which a parallel coordinates pick has none of,
        // and throws, so no listener after it hears of it: this one goes before it, and gives the event its none.
        graph._ev.prependListener("plotly_hover", (data) => {
            data.points ??= [];
            const hover = graph.layout?.meta;
            if (hover) {
                show(hover, data.curveNumber);
            }
        });
        graph._ev.prependListener("plotly_unhover", hide);
    };

    document.addEventListener(
        "pointermove",
        (event) => {
            const graph = /** @type {LinesGraph | null} */ (
                window.dlDom.closest(event.target, ".dl-parallel-coordinates .js-plotly-plot")
            );
            if (!graph) {
                hide();
                return;
            }
            listen(graph);
            cursor = { x: event.clientX, y: event.clientY };
            if (shown) {
                place(shown.card, cursor.x, cursor.y, shown.offset);
            }
        },
        { passive: true },
    );
    document.documentElement.addEventListener("pointerleave", hide);
    // A scroll moves the chart from under a tooltip fixed in the window.
    document.addEventListener("scroll", hide, { capture: true, passive: true });
})();
