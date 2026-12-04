// @ts-check
// What a viewer has changed in a chart without editing it (which layers are shown, say), and how they have chosen to look at
// it (whether its legend is open), kept in the browser for this tab.
//
// A chart whose type keeps viewer state (`ChartType.viewer_state_type`) names it by its card's `data-dl-view-key`, and
// reads and writes it here. Neither the chart nor the card needs the other: the chart draws what it is told, and the
// card's "View changed" bar (shown while there is a `state`) offers to save it as the chart's own settings, or to drop it.
//
// Each chart has one record, `{state, local}`. The `state` is what "Save as default" saves and what "View changed" is
// about. The `local` part is only how the viewer looks at the chart, which is no change to it: it is never saved and never
// says "View changed". A record is kept per experiment *and view* (`?view=`), so a chart in two views of one experiment
// is two. An edit that branches the page into a view of its own leaves what was changed before it with the view it was
// changed in.
//
// A plain script, and private to dlboard's own charts: the image chart calls `read`, `write` and the rest, and a click
// anywhere on a card's bar is handled here. Records are read from sessionStorage once and kept in memory after.
window.dlChartViewState = (() => {
    const EVENT = "dl-chart-view-state";
    /** @typedef {{ state: unknown, local: Record<string, unknown> }} ViewRecord */
    /** @type {ViewRecord} */
    const EMPTY = { state: null, local: {} };

    const scope = () => {
        const view = new URLSearchParams(window.location.search).get("view");
        return view ? `${window.location.pathname}?view=${view}` : window.location.pathname;
    };
    /** @param {string} key */
    const storageKey = (key) => `dl-chart-view:${scope()}:${key}`;

    /** @type {Map<string, ViewRecord>} */
    const records = new Map();
    /**
     * @param {string} key
     * @returns {ViewRecord}
     */
    const load = (key) => {
        const at = storageKey(key);
        const kept = records.get(at);
        if (kept) {
            return kept;
        }
        let found = null;
        try {
            found = JSON.parse(window.sessionStorage.getItem(at) ?? "null");
        } catch (_error) {
            // A browser that keeps nothing keeps nothing: the record starts empty.
        }
        /** @type {ViewRecord} */
        const record = { ...EMPTY, ...found };
        records.set(at, record);
        return record;
    };

    /**
     * @param {string} key
     * @param {ViewRecord} record
     */
    const save = (key, record) => {
        records.set(storageKey(key), record);
        try {
            window.sessionStorage.setItem(storageKey(key), JSON.stringify(record));
        } catch (_error) {
            // A browser that keeps nothing keeps nothing: the change still shows until the chart is drawn again.
        }
    };

    // Sets `data-dl-view-changed` on the cards of `key`, which is what shows their bar. A chart calls this when it draws, as
    // a card drawn again (a panel opened, a page of charts turned, a live update) shows its bar if it has state.
    /** @param {string} key */
    const mark = (key) => {
        const changed = load(key).state !== null;
        for (const card of document.querySelectorAll(".dl-chart-item[data-dl-view-key]")) {
            if (card.getAttribute("data-dl-view-key") === key) {
                card.toggleAttribute("data-dl-view-changed", changed);
            }
        }
    };

    /** @param {string} key */
    const read = (key) => load(key).state;

    /**
     * @param {string} key
     * @param {unknown} state
     */
    const write = (key, state) => {
        save(key, { ...load(key), state });
        mark(key);
    };

    // Forgets the state, and tells the chart to draw what it has saved. How the viewer looks at it is kept.
    /** @param {string} key */
    const clear = (key) => {
        save(key, { ...load(key), state: null });
        mark(key);
        document.dispatchEvent(new CustomEvent(EVENT, { detail: { key } }));
    };

    /** @param {string} key */
    const local = (key) => load(key).local;

    /**
     * @param {string} key
     * @param {Record<string, unknown>} change
     */
    const setLocal = (key, change) => {
        save(key, { ...load(key), local: { ...load(key).local, ...change } });
    };

    document.addEventListener("click", (event) => {
        const button =
            event.target instanceof Element ? event.target.closest(".dl-chart-view-bar button") : null;
        const key = button?.closest(".dl-chart-item[data-dl-view-key]")?.getAttribute("data-dl-view-key");
        if (!button || !key) {
            return;
        }
        if (button.classList.contains("dl-chart-view-reset")) {
            clear(key);
        } else if (button.classList.contains("dl-chart-view-save")) {
            // `set_props` is a Dash escape hatch outside its declared callbacks, as `_experiment_page_dragdrop.js` uses it.
            const store = button.closest(".dl-chart-view-bar")?.getAttribute("data-dl-save-store");
            if (store) {
                window.dash_clientside.set_props(store, {
                    data: { chart_id: key, state: read(key), nonce: Date.now() },
                });
            }
        }
    });

    return { read, write, clear, mark, local, setLocal, event: EVENT };
})();
