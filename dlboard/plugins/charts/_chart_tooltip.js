// Keeps every chart's hover tooltip inside the window (`_chart_tooltip.py`). Recharts places it beside the hovered point,
// free of its chart, and never turns it to the point's other side, so near the window's right edge it is drawn past it.
// Once Recharts has placed it, this turns it to the left of the point, as far off as Recharts put it on the right (or,
// with no room there either, against the window's edge), and lifts it off the window's bottom.
// It moves the tooltip by its `translate`, which Recharts never sets: where Recharts put it (its `transform`) is kept.
// It also puts on `window` (`dlChartTooltip`) what a chart that draws its own card, not Recharts', needs to build one and
// place it at the cursor the same way: the series band's (`series_band_tooltip.js`), parallel coordinates'.
window.dlChartTooltip = (() => {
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

    /**
     * An element of `className`, holding `children` (text as text, never as markup: a run's or a metric's name is the
     * user's).
     * @param {string} tag
     * @param {string} className
     * @param {(Node | string)[]} children
     */
    const element = (tag, className, ...children) => {
        const node = document.createElement(tag);
        node.className = className;
        node.append(...children);
        return node;
    };

    /**
     * A value as a tooltip says it: four significant digits, or an exponent where those would say nothing.
     * @param {number} value
     */
    const format = (value) => {
        const magnitude = Math.abs(value);
        return magnitude !== 0 && (magnitude < 1e-4 || magnitude >= 1e7)
            ? value.toExponential(3)
            : value.toLocaleString(undefined, { maximumSignificantDigits: 4 });
    };

    /**
     * Put `card`, fixed in the window, `offset` pixels right of the cursor at `x`, `y` (left of it, with no room on the
     * right), level with it as far as the window lets.
     * @param {HTMLElement} card
     * @param {number} x
     * @param {number} y
     * @param {number} offset
     */
    const place = (card, x, y, offset) => {
        const box = card.getBoundingClientRect();
        const right = x + offset;
        card.style.left = `${fits(right, box.width, window.innerWidth) ? right : Math.max(EDGE, x - offset - box.width)}px`;
        card.style.top = `${inside(y - box.height / 2, box.height, window.innerHeight)}px`;
    };

    /**
     * A line's key, as its chart draws it: its color, and its dash (an SVG `stroke-dasharray`).
     * @param {string} color
     * @param {string} [dash]
     */
    const swatch = (color, dash = "none") => {
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svg.setAttribute("class", "dl-chart-tooltip-swatch");
        svg.setAttribute("viewBox", "0 0 14 4");
        const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
        for (const [name, value] of Object.entries({ x1: 0, y1: 2, x2: 14, y2: 2, "stroke-width": 3 })) {
            line.setAttribute(name, String(value));
        }
        line.setAttribute("stroke", color);
        line.setAttribute("stroke-dasharray", dash);
        svg.append(line);
        return svg;
    };

    return { element, format, place, swatch };
})();
