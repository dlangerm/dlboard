// Registers dmc.LineChart's hover tooltip and its x-value formatters via DMC's "functions as props"
// mechanism (https://www.dash-mantine-components.com/functions-as-props).
//
// Recharts' XAxis only supports "number"/"category" scales -- no real time/date scale -- so a
// "date" x-axis (see `LineChartSettings.x_axis_type` in `line_chart.py`) is rendered as a plain
// numeric one, epoch-milliseconds-valued, and a "time" x-axis as a plain numeric one valued in
// elapsed seconds. The formatters below turn those raw numbers back into something readable, both
// on the axis ticks and in the tooltip; `line_chart.py` passes the matching one as the tooltip's
// `labelFormatter`, which `lineChartTooltip` then uses for every x-value it shows.
window.dashMantineFunctions = window.dashMantineFunctions || {};

// More rows than this and the tooltip outgrows the chart it describes; the rest are summarized.
const DLBOARD_TOOLTIP_MAX_ROWS = 10;

/** @param {number} totalSeconds */
function dlboardFormatDuration(totalSeconds) {
    let seconds = Math.round(totalSeconds);
    const sign = seconds < 0 ? "-" : "";
    seconds = Math.abs(seconds);
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    const secs = seconds % 60;
    /** @param {number} n */
    const pad = (n) => String(n).padStart(2, "0");
    return hours > 0 ? `${sign}${hours}:${pad(minutes)}:${pad(secs)}` : `${sign}${minutes}:${pad(secs)}`;
}

// Five significant digits reads well for losses and accuracies alike; very large or very small
// magnitudes switch to exponent form rather than growing a long run of zeros.
/** @param {unknown} value */
function dlboardFormatValue(value) {
    if (typeof value !== "number" || !Number.isFinite(value)) {
        return String(value);
    }
    const magnitude = Math.abs(value);
    if (magnitude !== 0 && (magnitude < 1e-4 || magnitude >= 1e7)) {
        return value.toExponential(3);
    }
    return value.toLocaleString(undefined, { maximumSignificantDigits: 5 });
}

/**
 * A line's logged points, in x order: where each is on the axis, and the chart's row that holds it.
 * @typedef {{ at: number[], rows: Record<string, unknown>[] }} LinePoints
 */

/**
 * The points of each line of the charts hovered so far, by the rows they were drawn from: read once a chart's rows, not at
 * every move of the cursor, and dropped with them.
 * @type {WeakMap<Record<string, unknown>[], Map<string, LinePoints>>}
 */
const DLBOARD_LINE_POINTS = new WeakMap();

// Where an x is on its axis: a time is sent as text.
/** @param {unknown} x */
function dlboardAxisPosition(x) {
    return typeof x === "number" ? x : Date.parse(String(x));
}

/**
 * The points of each line in `rows` (`_rows` in `line_chart.py`), which hold only the lines logged at their x.
 * @param {Record<string, unknown>[]} rows
 * @param {string} axisName
 */
function dlboardLinePoints(rows, axisName) {
    const known = DLBOARD_LINE_POINTS.get(rows);
    if (known) {
        return known;
    }
    /** @type {Map<string, LinePoints>} */
    const lines = new Map();
    for (const row of rows) {
        const at = dlboardAxisPosition(row[axisName]);
        for (const name of Object.keys(row)) {
            if (name === axisName) {
                continue;
            }
            const points = lines.get(name) || { at: [], rows: [] };
            points.at.push(at);
            points.rows.push(row);
            lines.set(name, points);
        }
    }
    DLBOARD_LINE_POINTS.set(rows, lines);
    return lines;
}

/**
 * Which of a line's points is nearest `x`, the earlier of two as near; -1 outside the range the line was logged over, or a
 * run that stopped early would show its final value out to the longest run's last step, as if it had kept logging it.
 * @param {LinePoints | undefined} points
 * @param {number} x
 */
function dlboardNearestPoint(points, x) {
    if (!points || !(x >= points.at[0] && x <= points.at[points.at.length - 1])) {
        return -1;
    }
    // The first point at or past `x`.
    let low = 0;
    let high = points.at.length - 1;
    while (low < high) {
        const middle = (low + high) >> 1;
        if (points.at[middle] < x) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    return low > 0 && x - points.at[low - 1] <= points.at[low] - x ? low - 1 : low;
}

/**
 * What a line's point nearest `x` says: its value, and the x it was logged at. A long run's point stands for a slice of its
 * steps (`_rows` in `line_chart.py`), drawn from the lowest value logged in it, where it starts, to the highest, where it ends:
 * either end says both, over the x's of the slice, since neither value was logged at its own.
 * @typedef {{ value: unknown, low: unknown, from?: unknown, at: unknown, raw?: unknown }} NearestValue
 * @param {LinePoints | undefined} points
 * @param {string} name
 * @param {string} axisName
 * @param {number} x
 * @returns {NearestValue | null}
 */
function dlboardNearestValue(points, name, axisName, x) {
    let index = dlboardNearestPoint(points, x);
    if (!points || index < 0) {
        return null;
    }
    const row = points.rows[index];
    const raw = row[`${name}__raw`];
    if (raw != null) {
        return { value: row[name], low: row[`${name}__low`] ?? raw, at: row[axisName], raw };
    }
    /** @param {number} at */
    const endsSlice = (at) => points.rows[at]?.[`${name}__slice`] != null;
    if (endsSlice(index + 1)) {
        index += 1;
    }
    const end = points.rows[index];
    const start = endsSlice(index) ? points.rows[index - 1] : end;
    return { value: end[name], low: start[name], from: start[axisName], at: end[axisName] };
}

/**
 * A slice's lowest value and its highest, or the one value when they are the same, as they are for a single logged point.
 * @param {unknown} low
 * @param {unknown} high
 */
function dlboardFormatRange(low, high) {
    if (low === high) {
        return dlboardFormatValue(high);
    }
    return `${dlboardFormatValue(low)} to ${dlboardFormatValue(high)}`;
}

// The custom `content` of the tooltip: the hovered x-value under its axis name, then one row per
// run, highest value first, under the chart's own title (the full metric name -- every value below
// is a value of it). `line_chart.py` passes the chart's `series`, `xAxisName`, `chartTitle` and `chartId`
// alongside the usual tooltip props. Every run shows its *nearest* logged value, not just runs that
// logged exactly at the hovered x: runs routinely log at different x's, and would pop in and out of the
// tooltip depending on exactly which is hovered. Recharts hands over the hovered row alone, so the rest
// are read from the chart itself, by its id. The x a value came from is shown beside the run's name
// whenever the header does not say it, so it never reads as if it were logged right at the cursor. A run with no value
// here (the cursor is outside the range it logged over) is left out entirely.
/**
 * A line of the chart, as `line_chart.py` names it to the tooltip.
 * @typedef {{ name: string, label: string, color: string, strokeDasharray?: string }} LineSeries
 * What the tooltip is handed: Recharts' own props, and what `line_chart.py` passes beside them.
 * @typedef {{
 *     active?: boolean,
 *     payload?: { payload: Record<string, unknown> }[],
 *     labelFormatter?: (x: unknown, payload: unknown) => string,
 *     series?: LineSeries[],
 *     xAxisName: string,
 *     chartTitle?: string,
 *     chartId: Record<string, string>,
 * }} TooltipProps
 */
/** @param {TooltipProps} props */
window.dashMantineFunctions.lineChartTooltip = (props) => {
    const h = window.React.createElement;
    const row = props.active && props.payload && props.payload.length ? props.payload[0].payload : null;
    if (!row) {
        return null;
    }
    const axisName = props.xAxisName;
    const hoveredX = row[axisName];
    const at = dlboardAxisPosition(hoveredX);
    // A live update can take the chart off the page while the cursor is still over it.
    const chart = window.dash_component_api.getLayout(props.chartId);
    const rows = /** @type {Record<string, unknown>[]} */ (chart ? chart.props.data : []);
    const points = dlboardLinePoints(rows, axisName);
    /** @param {unknown} x */
    const formatX = (x) => (props.labelFormatter ? props.labelFormatter(x, props.payload) : String(x));
    const runs = (props.series || [])
        .map((s) => {
            return { series: s, ...dlboardNearestValue(points.get(s.name), s.name, axisName, at) };
        })
        .filter((run) => run.value != null)
        .sort((a, b) => Number(b.value) - Number(a.value));
    const shown = runs.slice(0, DLBOARD_TOOLTIP_MAX_ROWS);
    const hidden = runs.length - shown.length;
    // Long runs of a metric are cut into the same slices, so the steps of the one under the cursor are said once, in the
    // header: beside every run's name there is no room for them.
    const slice = shown.find(
        (run) =>
            run.from != null &&
            dlboardAxisPosition(run.from) <= at &&
            at <= dlboardAxisPosition(run.at) &&
            run.from !== run.at,
    );
    const header = slice ? { from: slice.from, at: slice.at } : { from: hoveredX, at: hoveredX };
    /** @param {unknown} from @param {unknown} to */
    const formatSpan = (from, to) => (from === to ? formatX(to) : `${formatX(from)} to ${formatX(to)}`);

    return h(
        "div",
        { className: "dl-chart-tooltip" },
        props.chartTitle ? h("div", { className: "dl-chart-tooltip-title" }, props.chartTitle) : null,
        h(
            "div",
            { className: "dl-chart-tooltip-header" },
            h("span", { className: "dl-chart-tooltip-axis" }, axisName),
            h("span", { className: "dl-chart-tooltip-x" }, formatSpan(header.from, header.at)),
        ),
        shown.map((run) =>
            h(
                "div",
                { className: "dl-chart-tooltip-row", key: run.series.name },
                // The run's line as the chart draws it, in its color and dash (`series_dash`).
                h(
                    "svg",
                    { className: "dl-chart-tooltip-swatch", viewBox: "0 0 14 4" },
                    h("line", {
                        x1: 0,
                        y1: 2,
                        x2: 14,
                        y2: 2,
                        stroke: run.series.color,
                        strokeWidth: 3,
                        strokeDasharray: run.series.strokeDasharray,
                    }),
                ),
                h(
                    "span",
                    { className: "dl-chart-tooltip-label" },
                    h("span", { className: "dl-chart-tooltip-name" }, run.series.label),
                    (run.from ?? run.at) !== header.from || run.at !== header.at
                        ? h(
                              "span",
                              { className: "dl-chart-tooltip-source" },
                              `@ ${formatSpan(run.from ?? run.at, run.at)}`,
                          )
                        : null,
                ),
                h(
                    "span",
                    { className: "dl-chart-tooltip-value" },
                    // A smoothed run's value is one number: what it was logged as in that slice is beside it.
                    run.raw != null ? dlboardFormatValue(run.value) : dlboardFormatRange(run.low, run.value),
                    run.raw != null
                        ? h(
                              "span",
                              { className: "dl-chart-tooltip-raw" },
                              ` (${dlboardFormatRange(run.low, run.raw)})`,
                          )
                        : null,
                ),
            ),
        ),
        hidden > 0 ? h("div", { className: "dl-chart-tooltip-more" }, `+${hidden} more`) : null,
    );
};

window.dashMantineFunctions.lineChartTooltipLabel = (/** @type {unknown} */ label) =>
    typeof label === "number" ? label.toLocaleString() : String(label);

window.dashMantineFunctions.lineChartTooltipLabelDate = (/** @type {number} */ label) =>
    new Date(label).toLocaleString();

window.dashMantineFunctions.lineChartTooltipLabelTime = (/** @type {number} */ label) =>
    dlboardFormatDuration(label);

window.dashMantineFunctions.lineChartDateTick = (/** @type {number} */ value) =>
    new Date(value).toLocaleString();

window.dashMantineFunctions.lineChartTimeTick = (/** @type {number} */ value) => dlboardFormatDuration(value);

// A y-axis tick: four significant digits at most (float noise like 0.30000000000000004 is what
// made ticks wider than the axis), exponent form for the very small and very large.
window.dashMantineFunctions.lineChartValueTick = (/** @type {unknown} */ value) => {
    if (typeof value !== "number" || !Number.isFinite(value)) {
        return String(value);
    }
    const magnitude = Math.abs(value);
    if (magnitude !== 0 && (magnitude < 1e-3 || magnitude >= 1e5)) {
        return value.toExponential(1).replace("e+", "e");
    }
    return String(parseFloat(value.toPrecision(4)));
};
