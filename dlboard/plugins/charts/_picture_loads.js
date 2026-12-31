// The downloads of the pictures on the page, and of the layers over them: a few at a time, of what is in view, and only of
// what is still wanted when its turn comes. One move of a synced panel's slider asks for a picture and its layers for every
// run of every chart, and over HTTP/2 a browser sends them all at once: enough to take every thread of a web worker, and
// have a training run's uploads wait behind them (#1063).
//
// Each download is for an element (an `<img>`, a layer's holder) which waits for one thing at a time: asked again before
// its turn comes, it gets the latest alone, and one that has left the page gets nothing.
window.dlPictureLoads = (() => {
    // As many as a browser opens connections to a server over HTTP/1.1, which leaves most of a worker's threads (16 by
    // default) to everything else.
    const AT_ONCE = 6;
    // How far out of view something is fetched already, to be there when it is scrolled to.
    const AHEAD = "400px";

    /** @type {Map<Element, { frame: Element, load: () => Promise<unknown> }>} */
    const waiting = new Map();
    /** @type {Set<Element>} */
    const loading = new Set();
    /** @type {WeakMap<Element, boolean>} */
    const inView = new WeakMap();

    const next = () => {
        for (const [element, { frame, load }] of waiting) {
            if (loading.size >= AT_ONCE) {
                return;
            }
            if (!element.isConnected) {
                waiting.delete(element);
            } else if (inView.get(frame) && !loading.has(element)) {
                waiting.delete(element);
                loading.add(element);
                load().finally(() => {
                    loading.delete(element);
                    next();
                });
            }
        }
    };
    const watcher = new IntersectionObserver(
        (changes) => {
            for (const { target, isIntersecting } of changes) {
                inView.set(target, isIntersecting);
            }
            next();
        },
        { rootMargin: AHEAD },
    );

    // Calls `load` (whose promise settles once it has loaded, or failed to) when it is `element`'s turn and its `frame`, the
    // box it is shown in, is in view. In the enlarged view (`data-dl-zoomable`) that is at once: it is what someone is
    // looking at, not to wait behind the thumbnails under it.
    /**
     * @param {Element} element
     * @param {Element} frame
     * @param {() => Promise<unknown>} load
     */
    const queue = (element, frame, load) => {
        if (frame.closest("[data-dl-zoomable]")) {
            load();
            return;
        }
        waiting.set(element, { frame, load });
        if (!inView.has(frame)) {
            inView.set(frame, false);
            watcher.observe(frame);
        }
        next();
    };

    /**
     * Has `element` wait for nothing: it shows what is wanted already.
     * @param {Element} element
     */
    const forget = (element) => {
        waiting.delete(element);
    };

    return { queue, forget };
})();
