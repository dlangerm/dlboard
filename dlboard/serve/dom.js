// What the page's scripts ask of its elements: served on every page (`app.py`), before any of them runs.
window.dlDom = {
    /**
     * The element `target` is, or is in, that `selector` matches: none for a target that is not an element (an event's
     * target can be the document, the window, or a text node).
     * @param {EventTarget | null | undefined} target
     * @param {string} selector
     * @returns {HTMLElement | null}
     */
    closest(target, selector) {
        return target instanceof Element
            ? /** @type {HTMLElement | null} */ (target.closest(selector))
            : null;
    },
};
