// Asks for a chart when it comes into view. A page arrives with a loader in each chart's place (`waiting_body` in
// `_chart_view.py`), and a chart is read and drawn only once someone can see where it goes: with the others of its panel that are
// in view, by one request, for the server to ask the database once for what they share.
//
// A page asks for a few panels at a time, however many are in view and however it is scrolled: each request goes by one of
// the page's lanes (`chart_lanes` in `_chart_lanes.py`), which carries one at a time. The rest in view wait their turn
// here, not on the server, and a chart scrolled away before its turn is never asked for. One drawn stays drawn.
//
// It stays drawn when its place leaves the page too (another tab, another page of a panel). The latest charts drawn are
// kept here as Dash holds them, each by what it was drawn as (`data-dl-drawn-as`, `drawn_as` in `_chart_view.py`), and a
// place that asks for one of those gets it back at once, by no lane (`charts_put_back.js` puts it there). One request then
// asks the server which of the charts on the page have changed meanwhile (`recheck` in `_chart_lanes.py`).
window.dlKeptCharts = (() => {
    // A chart just below the fold is asked for too, after those in view, so scrolling a little finds it drawn.
    const MARGIN = "200px";
    // Once the page is scrolled, charts are asked for when no other has come into view for this long: not those passed by.
    const SETTLED_MS = 150;
    // How long a chart whose request is over may take to show before its place says that it did not load.
    const SHOWN_MS = 1000;

    // The most charts kept: several tabs of them. Each is up to a megabyte or so, as many runs' points are.
    const KEPT = 60;
    // How long after a chart is put back the server is asked about it: with those put back since, as the page is scrolled.
    const RECHECK_MS = 300;

    const loaders = document.getElementsByClassName("dl-chart-waiting");
    const lanes = document.getElementsByClassName("dl-chart-lane");
    const bodies = document.getElementsByClassName("dl-chart-body");

    /**
     * The id of the place a loader keeps, a new one for each wait, though React may draw the next in the same element.
     * @param {Element} loader
     */
    const placeOf = (loader) => loader.parentElement?.id ?? "";
    /** @param {string} place A place's id, as Dash writes it. */
    const panelOf = (place) => JSON.parse(place).panel;
    /** @param {Element} element */
    const chartOf = (element) => element.closest("[data-chart-id]")?.getAttribute("data-chart-id") ?? "";

    /** @type {WeakMap<Element, string>} The place each loader was last seen keeping. */
    const watched = new WeakMap();
    /** @type {Set<Element>} The loaders in view, for long enough to be asked for. */
    const wanted = new Set();
    /** @type {WeakMap<Element, string[]>} The places each busy lane was asked to fill, all of one panel. */
    const carrying = new WeakMap();
    /**
     * The places whose request is over. One whose chart did not come is not asked for again but by the viewer, or a server
     * that cannot answer would be asked over and over by every page open on it.
     * @type {Set<string>}
     */
    const answered = new Set();
    /** @type {WeakSet<Element>} */
    const measured = new WeakSet();
    /** @type {Map<string, number>} How tall each chart was when last drawn, by its id. */
    const heights = new Map();
    /** @type {Set<Element>} The loaders that came into view as the page was scrolled, until it stays where it is. */
    const settling = new Set();
    /** @type {ReturnType<typeof setTimeout> | undefined} */
    let settled;
    let scrolled = false;
    /** @type {Map<string, unknown>} What each chart drawn holds, by what it was drawn as: the latest last. */
    const kept = new Map();
    /** @type {Map<string, string>} What the chart to put back in each of these places was drawn as. */
    const puttingBack = new Map();
    let timesPutBack = 0;
    /** @type {ReturnType<typeof setTimeout> | undefined} */
    let recheck;

    /**
     * The places to ask for next, all of one panel: those of the first on the page with a chart in view, then of the first
     * with one just out of it. With a panel's charts in view go those of its just below.
     */
    const next = () => {
        const asked = new Set([...answered, ...[...lanes].flatMap((lane) => carrying.get(lane) ?? [])]);
        const waiting = [...loaders].filter((loader) => wanted.has(loader) && !asked.has(placeOf(loader)));
        const first =
            waiting.find((loader) => {
                const { top, bottom } = loader.getBoundingClientRect();
                return bottom > 0 && top < window.innerHeight;
            }) ?? waiting[0];
        return first
            ? waiting.map(placeOf).filter((place) => panelOf(place) === panelOf(placeOf(first)))
            : [];
    };

    const ask = () => {
        for (const lane of lanes) {
            const places = carrying.has(lane) ? [] : next();
            if (places.length > 0) {
                carrying.set(lane, places);
                window.dash_clientside.set_props(JSON.parse(lane.id), {
                    "data-ask": `[${places.join()}]`,
                });
            }
        }
    };

    /** @param {string} place */
    const checkShown = (place) => {
        for (const loader of loaders) {
            if (placeOf(loader) === place) {
                loader.setAttribute("data-dl-failed", "");
            }
        }
    };

    /**
     * Keep the chart a body holds, as it is now. Only a reference to what Dash holds of it, which is never changed in place.
     * @param {Element} body
     */
    const keep = (body) => {
        const drawnAs = body.querySelector("[data-dl-drawn-as]")?.getAttribute("data-dl-drawn-as");
        if (!drawnAs || body.querySelector(".dl-chart-waiting")) {
            return;
        }
        // The chart itself, whether it was drawn in its loader's place or a live update replaced that.
        let drawn = window.dash_component_api.getLayout(JSON.parse(body.id))?.props.children;
        if (drawn && !Array.isArray(drawn)) {
            drawn = /** @type {DashComponent} */ (drawn).props.children;
        }
        if (!Array.isArray(drawn)) {
            return;
        }
        kept.delete(drawnAs);
        kept.set(drawnAs, drawn);
        for (const oldest of kept.keys()) {
            if (kept.size <= KEPT) {
                break;
            }
            kept.delete(oldest);
        }
    };

    /**
     * Put the chart a loader waits for back in its place, if it is kept: whether it is.
     * @param {Element} loader
     */
    const putBack = (loader) => {
        const place = placeOf(loader);
        const drawnAs = loader.parentElement?.getAttribute("data-dl-drawn-as") ?? "";
        if (!kept.has(drawnAs) || answered.has(place)) {
            return false;
        }
        puttingBack.set(place, drawnAs);
        answered.add(place);
        timesPutBack += 1;
        window.dash_clientside.set_props("charts-put-back", { data: timesPutBack });
        setTimeout(() => checkShown(place), SHOWN_MS);
        clearTimeout(recheck);
        recheck = setTimeout(
            () => window.dash_clientside.set_props("charts-recheck", { data: timesPutBack }),
            RECHECK_MS,
        );
        return true;
    };

    /** Ask for the charts still in view once none has come into it for a while: all at once, so that a panel's go together. */
    const settle = () => {
        for (const loader of settling) {
            if (loader.isConnected) {
                wanted.add(loader);
            }
        }
        settling.clear();
        ask();
    };

    const inView = new IntersectionObserver(
        (entries) => {
            for (const { target, isIntersecting } of entries) {
                settling.delete(target);
                target.toggleAttribute("data-dl-in-view", isIntersecting); // since when, a loader is shown by
                if (!isIntersecting || !target.isConnected) {
                    wanted.delete(target);
                } else if (putBack(target)) {
                    // It costs the server nothing, so it does not wait to see whether the page is still being scrolled.
                } else if (scrolled) {
                    settling.add(target);
                    clearTimeout(settled);
                    settled = setTimeout(settle, SETTLED_MS);
                } else {
                    wanted.add(target);
                }
            }
            ask();
        },
        { rootMargin: MARGIN },
    );

    const drawn = new ResizeObserver((entries) => {
        for (const { target, contentRect } of entries) {
            if (contentRect.height > 0 && !target.querySelector(".dl-chart-waiting")) {
                heights.set(chartOf(target), contentRect.height);
            }
        }
    });

    const watch = () => {
        for (const body of bodies) {
            if (!measured.has(body)) {
                measured.add(body);
                drawn.observe(body);
            }
        }
        for (const loader of loaders) {
            if (watched.get(loader) === placeOf(loader)) {
                continue;
            }
            watched.set(loader, placeOf(loader));
            loader.removeAttribute("data-dl-failed");
            loader.removeAttribute("data-dl-in-view");
            // A chart drawn again (after an edit, say) keeps its place, so nothing under it moves meanwhile.
            const height = heights.get(chartOf(loader));
            if (loader instanceof HTMLElement) {
                loader.style.minHeight = height ? `${height}px` : "";
            }
            inView.unobserve(loader); // an element watched already is only reported when it comes or goes
            inView.observe(loader);
        }
    };

    new MutationObserver((changes) => {
        watch();
        /** @type {Set<Element>} */
        const changed = new Set();
        for (const { target, attributeName } of changes) {
            const body = window.dlDom.closest(
                target instanceof Text ? target.parentElement : target,
                ".dl-chart-body",
            );
            if (body) {
                changed.add(body);
            }
            if (attributeName !== "data-busy" || !(target instanceof Element)) {
                continue;
            }
            const places = carrying.get(target);
            if (places && target.getAttribute("data-busy") !== "true") {
                carrying.delete(target);
                for (const place of places) {
                    answered.add(place);
                    setTimeout(() => checkShown(place), SHOWN_MS);
                }
                ask();
            }
        }
        for (const body of changed) {
            keep(body);
        }
    }).observe(document.documentElement, {
        childList: true,
        characterData: true, // a chart's stamp, moved on by a live update that found its data the same
        subtree: true,
        attributeFilter: ["id", "data-busy"],
    });

    window.addEventListener(
        "scroll",
        () => {
            scrolled = true;
        },
        { capture: true, passive: true },
    );
    document.addEventListener("click", (event) => {
        const failed = window.dlDom.closest(event.target, ".dl-chart-waiting[data-dl-failed]");
        if (failed && window.dlDom.closest(event.target, "button")) {
            failed.removeAttribute("data-dl-failed");
            answered.delete(placeOf(failed));
            wanted.add(failed);
            ask();
        }
    });
    watch();

    return {
        take: (place) => {
            const drawn = kept.get(puttingBack.get(place) ?? "");
            puttingBack.delete(place);
            return drawn;
        },
    };
})();
