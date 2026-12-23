// Asks for a chart when it comes into view. A page arrives with a loader in each chart's place (`waiting_body` in
// `_chart_view.py`), and a chart is read and drawn only once someone can see where it goes, by a request of its own, so
// one that takes long doesn't keep the others waiting.
//
// A page asks for a few charts at a time, however many are in view and however it is scrolled: each request goes by one of
// the page's lanes (`chart_lanes` in `_chart_lanes.py`), which carries one at a time. The charts in view wait their turn
// here, not on the server, and one scrolled away before its turn is never asked for. One drawn stays drawn.
(() => {
    // A chart just below the fold is asked for too, after those in view, so scrolling a little finds it drawn.
    const MARGIN = "200px";
    // Once the page is scrolled, a chart is asked for only if it stays in view this long: not one that passes by.
    const SETTLED_MS = 150;
    // How long a chart whose request is over may take to show before its place says that it did not load.
    const SHOWN_MS = 1000;

    const loaders = document.getElementsByClassName("dl-chart-waiting");
    const lanes = document.getElementsByClassName("dl-chart-lane");
    const bodies = document.getElementsByClassName("dl-chart-body");

    /**
     * The id of the place a loader keeps, a new one for each wait, though React may draw the next in the same element.
     * @param {Element} loader
     */
    const placeOf = (loader) => loader.parentElement?.id ?? "";
    /** @param {Element} element */
    const chartOf = (element) => element.closest("[data-chart-id]")?.getAttribute("data-chart-id") ?? "";

    /** @type {WeakMap<Element, string>} The place each loader was last seen keeping. */
    const watched = new WeakMap();
    /** @type {Set<Element>} The loaders in view, for long enough to be asked for. */
    const wanted = new Set();
    /** @type {WeakMap<Element, string>} The place each busy lane was asked to fill. */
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
    /** @type {Map<Element, ReturnType<typeof setTimeout>>} */
    const settling = new Map();
    let scrolled = false;

    /** The next chart to ask for: the first on the page of those in view, then of those just out of it. */
    const next = () => {
        const asked = new Set([...answered, ...[...lanes].map((lane) => carrying.get(lane))]);
        /** @type {Element | null} */
        let near = null;
        for (const loader of loaders) {
            if (!wanted.has(loader) || asked.has(placeOf(loader))) {
                continue;
            }
            const { top, bottom } = loader.getBoundingClientRect();
            if (bottom > 0 && top < window.innerHeight) {
                return loader;
            }
            near ??= loader;
        }
        return near;
    };

    const ask = () => {
        for (const lane of lanes) {
            const loader = carrying.has(lane) ? null : next();
            if (loader) {
                carrying.set(lane, placeOf(loader));
                window.dash_clientside.set_props(JSON.parse(lane.id), { "data-ask": placeOf(loader) });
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

    const inView = new IntersectionObserver(
        (entries) => {
            for (const { target, isIntersecting } of entries) {
                clearTimeout(settling.get(target));
                settling.delete(target);
                if (!isIntersecting || !target.isConnected) {
                    wanted.delete(target);
                } else if (scrolled) {
                    const settle = () => {
                        settling.delete(target);
                        if (target.isConnected) {
                            wanted.add(target);
                            ask();
                        }
                    };
                    settling.set(target, setTimeout(settle, SETTLED_MS));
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
        for (const { target, attributeName } of changes) {
            if (attributeName !== "data-busy" || !(target instanceof Element)) {
                continue;
            }
            const place = carrying.get(target);
            if (place !== undefined && target.getAttribute("data-busy") !== "true") {
                carrying.delete(target);
                answered.add(place);
                setTimeout(() => checkShown(place), SHOWN_MS);
                ask();
            }
        }
    }).observe(document.documentElement, {
        childList: true,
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
})();
