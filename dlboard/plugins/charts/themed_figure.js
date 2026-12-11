// Plotly cannot read a CSS variable, so a themed chart's figure (`_themed_figure.py`) names its colors as `var(--dl-series-3)` (or
// `var(--dl-series-3)/0.12`, the same at an opacity), and this turns them into the colors the page's theme gives
// them (`plotly_colors.js`): when the figure arrives, and again whenever the color scheme changes. Every other chart
// draws a run in `series_color`'s variable, so a run is the same color in these charts as in the rest, in any theme.
/** @param {PlotlyFigure} tokens The figure, its colours named as CSS variables. */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function themedFigure(tokens) {
    const { resolve } = window.dlPlotlyColors;
    // On `window` because Dash takes this file as one function expression, with nothing outside it.
    window.dlThemedFigures ??= (() => {
        // Each themed chart's figure as the server sent it, by the DOM id of its graph, to draw again in a new scheme.
        const figures = new Map();
        const redraw = () => {
            for (const [domId, unresolved] of figures) {
                const graph = document.getElementById(domId)?.querySelector(".js-plotly-plot");
                if (!graph) {
                    figures.delete(domId);
                    continue;
                }
                const figure = resolve(unresolved);
                window.Plotly?.react(graph, figure); // its frames too: a slider (`histogram.py`) animates through them
            }
        };
        new MutationObserver(redraw).observe(document.documentElement, {
            attributes: true,
            attributeFilter: ["data-mantine-color-scheme"],
        });
        return { figures };
    })();
    // A pattern-matching id is the element's DOM id as JSON with its keys sorted.
    const id = /** @type {Record<string, string>} */ (
        window.dash_clientside.callback_context.outputs_list.id
    );
    window.dlThemedFigures.figures.set(JSON.stringify(id, Object.keys(id).sort()), tokens);
    return resolve(tokens);
}
