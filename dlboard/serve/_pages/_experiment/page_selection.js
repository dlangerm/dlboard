// Which panels and which charts are selected (`_page_selection.py`): ticked by the box each carries (or, of a tab's panels,
// all by the toolbar's) and kept by name or id, while the page pages, filters and switches tabs. The boxes are drawn
// unticked and the bars hidden, whatever is selected: this sets both.
(() => {
    /**
     * What there is to select of one kind: which boxes select it, what each is the box of, and its bar.
     * @typedef {{
     *     noun: string,
     *     box: string,
     *     nameOf(box: Element): string | null | undefined,
     *     bar: string,
     *     request(names: string[]): PanelsRequest | ChartsRequest,
     *     allBox?: string,
     *     every?(): string[],
     * }} Kind
     */

    /**
     * @param {Kind} kind
     * @returns {PageSelection}
     */
    function makeSelection(kind) {
        /** @type {Set<string>} */
        const selected = new Set();
        /** @type {HTMLElement | null} */
        let shownIn = null; // the bar of the page they are on: another bar is another page

        function tick() {
            for (const box of document.querySelectorAll(kind.box)) {
                box.setAttribute("aria-checked", String(selected.has(kind.nameOf(box) ?? "")));
            }
            const allBox = kind.allBox && document.querySelector(kind.allBox);
            if (allBox) {
                const every = kind.every?.() ?? [];
                const ticked = every.filter((name) => selected.has(name)).length;
                const all = ticked > 0 && ticked === every.length;
                allBox.setAttribute("aria-checked", ticked > 0 && !all ? "mixed" : String(all));
            }
        }
        const redraws = new MutationObserver(tick);

        function show() {
            tick();
            redraws.disconnect();
            if (selected.size > 0) {
                redraws.observe(document.body, {
                    childList: true,
                    subtree: true,
                    // What a box is of, written in place where a redraw finds the same component there.
                    attributeFilter: ["data-panel-name", "data-chart-id", "data-dl-selectable-panels"],
                });
            }
            const bar = document.getElementById(kind.bar);
            const count = bar?.querySelector(".dl-selection-count");
            if (bar && count) {
                bar.hidden = selected.size === 0;
                count.textContent = `${selected.size} ${kind.noun}${selected.size === 1 ? "" : "s"} selected`;
            }
        }

        document.addEventListener("click", (event) => {
            const box = window.dlDom.closest(event.target, kind.box);
            const allBox = kind.allBox ? window.dlDom.closest(event.target, kind.allBox) : null;
            if (box) {
                const name = kind.nameOf(box) ?? "";
                if (!selected.delete(name)) {
                    selected.add(name);
                }
            } else if (allBox) {
                for (const name of kind.every?.() ?? []) {
                    if (allBox.getAttribute("aria-checked") === "true") {
                        selected.delete(name);
                    } else {
                        selected.add(name);
                    }
                }
            } else if (window.dlDom.closest(event.target, `#${kind.bar} [data-dl-selection-clear]`)) {
                selected.clear();
            } else {
                const store = window.dlDom
                    .closest(event.target, `#${kind.bar} [data-dl-selection-to]`)
                    ?.getAttribute("data-dl-selection-to");
                if (store && selected.size > 0) {
                    window.dash_clientside.set_props(store, { data: kind.request([...selected]) });
                }
                return;
            }
            show();
        });

        return {
            dragged: (name) =>
                selected.has(name) ? [name, ...[...selected].filter((other) => other !== name)] : [name],
            add(names) {
                for (const name of names) {
                    selected.add(name);
                }
                show();
            },
            keep(names) {
                const bar = document.getElementById(kind.bar);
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
    }

    window.dlPageSelection = {
        panels: makeSelection({
            noun: "panel",
            box: ".dl-panel-select",
            nameOf: (box) => box.getAttribute("data-panel-name"),
            bar: "panel-selection-bar",
            request: (panels) => ({ panels }),
            allBox: ".dl-panel-select-all",
            // Those of the tab shown that its filter matches, on every page of them.
            every() {
                const names = document.querySelector("[data-dl-selectable-panels]");
                return JSON.parse(names?.getAttribute("data-dl-selectable-panels") ?? "[]");
            },
        }),
        charts: makeSelection({
            noun: "chart",
            box: ".dl-chart-select",
            nameOf: (box) => box.closest("[data-chart-id]")?.getAttribute("data-chart-id"),
            bar: "chart-selection-bar",
            request: (charts) => ({ charts }),
        }),
    };
})();
