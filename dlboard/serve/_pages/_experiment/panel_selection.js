// Which panels are selected (`_panel_selection.py`): ticked by the box in a panel's header and kept by name, while the
// panels page, filter and switch tabs. The boxes are drawn unticked and the bar hidden, whatever is selected: this sets both.
(() => {
    /** @type {Set<string>} */
    const selected = new Set();
    /** @type {HTMLElement | null} */
    let shownIn = null; // the bar of the page they are panels of: another bar is another page

    function tick() {
        for (const box of document.querySelectorAll(".dl-panel-select")) {
            box.setAttribute("aria-checked", String(selected.has(box.getAttribute("data-panel-name") ?? "")));
        }
    }
    const redraws = new MutationObserver(tick);

    function show() {
        tick();
        redraws.disconnect();
        if (selected.size > 0) {
            redraws.observe(document.body, { childList: true, subtree: true });
        }
        const bar = document.getElementById("panel-selection-bar");
        const count = document.getElementById("panel-selection-count");
        if (bar && count) {
            bar.hidden = selected.size === 0;
            count.textContent = `${selected.size} panel${selected.size === 1 ? "" : "s"} selected`;
        }
    }

    document.addEventListener("click", (event) => {
        const box = window.dlDom.closest(event.target, ".dl-panel-select");
        if (box) {
            const name = box.getAttribute("data-panel-name") ?? "";
            if (!selected.delete(name)) {
                selected.add(name);
            }
            show();
            return;
        }
        if (window.dlDom.closest(event.target, "[data-dl-panels-clear]")) {
            selected.clear();
            show();
            return;
        }
        const store = window.dlDom
            .closest(event.target, "[data-dl-panels-to]")
            ?.getAttribute("data-dl-panels-to");
        if (store && selected.size > 0) {
            /** @type {PanelsRequest} */
            const request = { panels: [...selected] };
            window.dash_clientside.set_props(store, { data: request });
        }
    });

    window.dlPanelSelection = {
        dragged: (name) =>
            selected.has(name) ? [name, ...[...selected].filter((other) => other !== name)] : [name],
        keep(names) {
            const bar = document.getElementById("panel-selection-bar");
            const there = new Set(bar === shownIn ? names : []);
            shownIn = bar;
            for (const name of selected) {
                if (!there.has(name)) {
                    selected.delete(name);
                }
            }
            show();
        },
    };
})();
