// Keeps every chart's hover tooltip inside the window (`_chart_tooltip.py`). Recharts places it beside the hovered point,
// free of its chart, and never turns it to the point's other side, so near the window's right edge it is drawn past it.
// Once Recharts has placed it, this turns it to the left of the point, as far off as Recharts put it on the right (or,
// with no room there either, against the window's edge), and lifts it off the window's bottom.
// It moves the tooltip by its `translate`, which Recharts never sets: where Recharts put it (its `transform`) is kept.
(() => {
    const EDGE = 4;

    /**
     * Whether a box from `start`, `size` long, is inside a window `room` long.
     * @param {number} start
     * @param {number} size
     * @param {number} room
     */
    const fits = (start, size, room) => start >= EDGE && start + size <= room - EDGE;

    /**
     * Where a box from `start`, `size` long, goes to be inside a window `room` long, moved as little as it can be.
     * @param {number} start
     * @param {number} size
     * @param {number} room
     */
    const inside = (start, size, room) => Math.max(Math.min(start, room - EDGE - size), EDGE);

    /** @param {HTMLElement} wrapper */
    const keepInWindow = (wrapper) => {
        const box = wrapper.getBoundingClientRect();
        if (box.width === 0) {
            return; // not measured yet: Recharts places it once it is
        }
        const shiftX = Number(wrapper.dataset.dlShiftX ?? 0);
        const shiftY = Number(wrapper.dataset.dlShiftY ?? 0);
        const left = box.left - shiftX;
        const top = box.top - shiftY;
        // The point it describes is under its chart's cursor (a line, or a bar's band), which a synced chart draws too.
        const cursor = wrapper.parentElement
            ?.querySelector(".recharts-tooltip-cursor")
            ?.getBoundingClientRect();
        const point = cursor ? cursor.left + cursor.width / 2 : left;
        const turned = point - (left - point) - box.width;
        const x = fits(left, box.width, window.innerWidth)
            ? left
            : fits(turned, box.width, window.innerWidth)
              ? turned
              : inside(left, box.width, window.innerWidth);
        const y = inside(top, box.height, window.innerHeight);
        // Whole pixels, and only a change of one: a box read back after a move can be off by a fraction of a pixel, and
        // each write is a change of style this observes again.
        const dx = Math.round(x - left);
        const dy = Math.round(y - top);
        if (Math.abs(dx - shiftX) < 1 && Math.abs(dy - shiftY) < 1) {
            return;
        }
        wrapper.dataset.dlShiftX = String(dx);
        wrapper.dataset.dlShiftY = String(dy);
        wrapper.style.translate = `${dx}px ${dy}px`;
    };

    // Recharts places a tooltip by its style, each time the hovered point changes: this follows it there.
    new MutationObserver((records) => {
        for (const { target } of records) {
            if (target instanceof HTMLElement && target.classList.contains("recharts-tooltip-wrapper")) {
                keepInWindow(target);
            }
        }
    }).observe(document.documentElement, { subtree: true, attributes: true, attributeFilter: ["style"] });
})();
