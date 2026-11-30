// The page's one floating hint (`dlboard/serve/_tooltip.py`): the label of whatever element marked `data-dl-hint` the pointer
// rests on, or the keyboard has focused, drawn in a single element on the page's body. Placed above its target, or below it
// when there is no room above, and kept inside the window, as Mantine's Tooltip places its portal; but it is no Dash
// component, so it costs no update of the page anything, however many elements on it have a hint (#878).
(() => {
    const GAP = 8;
    const EDGE = 4;
    const DEFAULT_DELAY_MS = 150;

    let bubble = null;
    let target = null;
    let timer = null;

    const bubbleOf = () => {
        if (!bubble) {
            bubble = document.createElement("div");
            bubble.className = "dl-hint-bubble";
            bubble.setAttribute("role", "tooltip");
            bubble.hidden = true;
        }
        if (!bubble.isConnected) {
            document.body.append(bubble);
        }
        return bubble;
    };

    // Above `marked`, centred on it, or below it if it is too near the top; never past either side of the window.
    const place = (marked) => {
        const shown = bubbleOf();
        const box = marked.getBoundingClientRect();
        const below = box.top - shown.offsetHeight - GAP < EDGE;
        const top = below ? box.bottom + GAP : box.top - shown.offsetHeight - GAP;
        const centre = box.left + box.width / 2;
        const left = Math.min(
            Math.max(centre - shown.offsetWidth / 2, EDGE),
            window.innerWidth - shown.offsetWidth - EDGE,
        );
        shown.style.top = `${top}px`;
        shown.style.left = `${left}px`;
        // The arrow points at the target's centre, wherever the bubble had to move to stay in the window.
        shown.style.setProperty("--dl-hint-arrow", `${centre - left}px`);
        shown.toggleAttribute("data-dl-below", below);
    };

    const show = (marked) => {
        const shown = bubbleOf();
        shown.textContent = marked.dataset.dlHint;
        shown.toggleAttribute("data-dl-multiline", marked.hasAttribute("data-dl-hint-multiline"));
        shown.style.width = marked.dataset.dlHintWidth ? `${marked.dataset.dlHintWidth}px` : "";
        shown.hidden = false;
        place(marked);
    };

    const hide = () => {
        clearTimeout(timer);
        target = null;
        if (bubble) {
            bubble.hidden = true;
        }
    };

    // Shows `marked`'s hint after its delay, unless something else is hovered or focused first.
    const aim = (marked) => {
        if (marked === target) {
            return;
        }
        hide();
        if (!marked?.dataset.dlHint) {
            return;
        }
        target = marked;
        const delay = Number(marked.dataset.dlHintDelay ?? DEFAULT_DELAY_MS);
        timer = setTimeout(() => {
            if (target === marked && marked.isConnected) {
                show(marked);
            }
        }, delay);
    };

    document.addEventListener("pointerover", (event) => aim(event.target.closest?.("[data-dl-hint]")));
    document.addEventListener("pointerout", (event) => {
        if (target && !target.contains(event.relatedTarget)) {
            hide();
        }
    });
    document.addEventListener("focusin", (event) => aim(event.target.closest?.("[data-dl-hint]")));
    document.addEventListener("focusout", hide);
    // A click acts on the target, and a scroll moves it out from under its hint: either way the hint goes.
    document.addEventListener("pointerdown", hide);
    document.addEventListener("scroll", hide, true);
})();
