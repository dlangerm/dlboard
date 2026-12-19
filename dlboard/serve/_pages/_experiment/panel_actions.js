// A panel's actions menu (`_panel_actions.py`), built here when the panel's button is clicked and gone when it closes: it
// is no Dash component, so a page of panels pays nothing for their menus. What it holds is the page's `PanelMenu`; the
// panel's own settings come from its button (`PanelActions`). A command sets its store to the panel it is of; a change of
// a setting sets the panel's settings, as they now are, on the page's edit store.
(() => {
    const EDGE = 4;
    const GAP = 4;

    /** @type {HTMLDivElement | null} */
    let menu = null;
    /** @type {HTMLElement | null} */
    let opener = null;

    const close = () => {
        menu?.remove();
        menu = null;
        opener?.setAttribute("aria-expanded", "false");
        opener = null;
    };

    /**
     * @param {string} tag
     * @param {string} className
     * @param {(Node | string)[]} children
     */
    const element = (tag, className, ...children) => {
        const made = document.createElement(tag);
        made.className = className;
        made.append(...children);
        return made;
    };

    /** @param {string} iconClass */
    const glyph = (iconClass) => {
        const shown = element("span", `dl-icon ${iconClass}`);
        shown.setAttribute("aria-hidden", "true");
        return shown;
    };

    /**
     * Under `button`, its right edge at the button's, kept inside the window.
     * @param {HTMLElement} shown
     * @param {HTMLElement} button
     */
    const place = (shown, button) => {
        const box = button.getBoundingClientRect();
        const { width, height } = shown.getBoundingClientRect();
        const below = box.bottom + GAP + height <= window.innerHeight - EDGE;
        shown.style.top = `${Math.max(below ? box.bottom + GAP : box.top - GAP - height, EDGE)}px`;
        shown.style.left = `${Math.min(Math.max(box.right - width, EDGE), window.innerWidth - width - EDGE)}px`;
    };

    /**
     * Picking `item` of `actions`' panel: its store is set to the panel.
     * @param {PanelActions} actions
     * @param {PanelMenuItem} item
     */
    const command = (actions, item) => {
        const picked = element("button", `dl-panel-menu-item${item.danger ? " dl-panel-menu-danger" : ""}`);
        picked.setAttribute("type", "button");
        picked.setAttribute("role", "menuitem");
        picked.append(glyph(item.icon), element("span", "", item.label));
        picked.addEventListener("click", () => {
            close();
            /** @type {PanelCommandRequest} */
            const request = { panel: actions.panel };
            window.dash_clientside.set_props(
                { command: item.command, type: "panel-command" },
                { data: request },
            );
        });
        return picked;
    };

    /**
     * Ask for `actions`' panel to have `settings`, and keep them on its button for the next time its menu opens.
     * @param {HTMLElement} button
     * @param {PanelActions} actions
     * @param {PanelSettings} settings
     */
    const edit = (button, actions, settings) => {
        /** @type {PanelActions} */
        const changed = { ...actions, settings };
        button.dataset.dlPanelActions = JSON.stringify(changed);
        window.dash_clientside.set_props("panel-edit-request", { data: changed });
        return changed;
    };

    /**
     * A grid's column count is only CSS: applied here the instant it changes, to the panel's grid and to any chart in it
     * that lays out a grid of its own by it (the image series' runs), rather than waiting for the page to be drawn again.
     * @param {string} panel
     * @param {number} columns
     */
    const applyColumns = (panel, columns) => {
        // A pattern-matching id is the element's DOM id as JSON with its keys sorted.
        const id = { panel, type: "panel-grid" };
        const grid = document.getElementById(JSON.stringify(id));
        if (!grid) {
            return;
        }
        window.dash_clientside.set_props(id, { cols: columns });
        for (const follower of grid.querySelectorAll("[data-dl-follow-panel-columns]")) {
            if (follower instanceof HTMLElement) {
                // Kept, for a grid the browser builds again later, a page at a time.
                follower.dataset.dlColumns = String(columns);
                follower.style.setProperty(
                    "--sg-cols",
                    String(Math.max(Math.min(columns, follower.childElementCount), 1)),
                );
            }
        }
    };

    /**
     * The panel's settings: a change of sync or layout draws the page again, so the menu closes with it; the column count
     * changes as it is typed, and a field left with no whole number in range in it shows the count again.
     * @param {HTMLElement} button
     * @param {PanelActions} opened
     * @param {PanelMenu} shape
     */
    const settings = (button, opened, shape) => {
        let actions = opened;
        const sync = /** @type {HTMLInputElement} */ (element("input", ""));
        sync.type = "checkbox";
        sync.setAttribute("role", "switch");
        sync.checked = actions.settings.sync;
        sync.addEventListener("change", () => {
            close();
            edit(button, actions, { ...actions.settings, sync: sync.checked });
        });
        const shown = [element("label", "dl-panel-menu-switch", sync, shape.sync_label)];

        const layouts = element("div", "dl-panel-menu-layouts");
        layouts.setAttribute("role", "radiogroup");
        for (const [layout, label] of Object.entries(shape.layouts)) {
            const option = element("button", "dl-panel-menu-layout", label);
            option.setAttribute("role", "radio");
            option.setAttribute("aria-checked", String(layout === actions.settings.layout));
            option.addEventListener("click", () => {
                close();
                if (layout !== actions.settings.layout) {
                    edit(button, actions, {
                        ...actions.settings,
                        layout: /** @type {PanelSettings["layout"]} */ (layout),
                    });
                }
            });
            layouts.append(option);
        }
        shown.push(layouts);

        if (actions.settings.layout === "grid") {
            const columns = /** @type {HTMLInputElement} */ (element("input", "dl-panel-menu-columns"));
            columns.inputMode = "numeric";
            columns.setAttribute("aria-label", shape.columns_label);
            columns.value = String(actions.settings.grid_columns);
            const typed = () => {
                const count = Number(columns.value.trim());
                return Number.isInteger(count) && count >= shape.min_columns && count <= shape.max_columns
                    ? count
                    : null;
            };
            columns.addEventListener("input", () => {
                const count = typed();
                if (count !== null && count !== actions.settings.grid_columns) {
                    applyColumns(actions.panel, count);
                    actions = edit(button, actions, { ...actions.settings, grid_columns: count });
                }
            });
            columns.addEventListener("blur", () => {
                if (typed() === null) {
                    columns.value = String(actions.settings.grid_columns);
                }
            });
            /** @param {number} by */
            const step = (by) => {
                const from = typed() ?? actions.settings.grid_columns;
                columns.value = String(Math.min(Math.max(from + by, shape.min_columns), shape.max_columns));
                columns.dispatchEvent(new Event("input"));
            };
            // Up and down step the count, as in a number field, rather than move along the menu.
            columns.addEventListener("keydown", (event) => {
                if (event.key === "ArrowUp" || event.key === "ArrowDown") {
                    event.preventDefault();
                    event.stopPropagation();
                    step(event.key === "ArrowUp" ? 1 : -1);
                }
            });
            /**
             * @param {number} by
             * @param {string} label
             */
            const stepper = (by, label) => {
                const made = /** @type {HTMLButtonElement} */ (
                    element("button", "dl-panel-menu-step", glyph(shape.step_icon))
                );
                made.type = "button";
                made.tabIndex = -1;
                made.setAttribute("aria-label", label);
                made.addEventListener("click", () => step(by));
                return made;
            };
            shown.push(
                element(
                    "div",
                    "dl-panel-menu-columns-field",
                    columns,
                    element(
                        "div",
                        "dl-panel-menu-steps",
                        stepper(1, "More columns"),
                        stepper(-1, "Fewer columns"),
                    ),
                ),
            );
        }
        return element("div", "dl-panel-menu-settings", ...shown);
    };

    /** @param {HTMLElement} button */
    const open = (button) => {
        const described = document.querySelector("[data-dl-panel-menu]");
        if (!(described instanceof HTMLElement) || !button.dataset.dlPanelActions) {
            return;
        }
        /** @type {PanelMenu} */
        const shape = JSON.parse(described.dataset.dlPanelMenu ?? "");
        /** @type {PanelActions} */
        const actions = JSON.parse(button.dataset.dlPanelActions);
        const groups = shape.groups.map((group) =>
            element(
                "div",
                "dl-panel-menu-group",
                ...(group.heading ? [element("div", "dl-panel-menu-heading", group.heading)] : []),
                ...group.items.map((item) => command(actions, item)),
            ),
        );
        groups.splice(-1, 0, settings(button, actions, shape));
        menu = /** @type {HTMLDivElement} */ (element("div", "dl-panel-menu", ...groups));
        menu.setAttribute("role", "menu");
        menu.setAttribute("aria-label", `${actions.panel}: panel actions`);
        document.body.append(menu);
        place(menu, button);
        opener = button;
        button.setAttribute("aria-expanded", "true");
        menu.querySelector("button")?.focus();
    };

    document.addEventListener("click", (event) => {
        const button = window.dlDom.closest(event.target, "[data-dl-panel-actions]");
        if (button) {
            const again = button === opener;
            close();
            if (!again) {
                open(button);
            }
        } else if (menu && !(event.target instanceof Node && menu.contains(event.target))) {
            close();
        }
    });
    document.addEventListener("keydown", (event) => {
        if (!menu) {
            return;
        }
        const items = [...menu.querySelectorAll("button:not([tabindex='-1']), input")].filter(
            (item) => item instanceof HTMLElement,
        );
        const at = items.indexOf(/** @type {HTMLElement} */ (document.activeElement));
        switch (event.key) {
            case "Escape": {
                const back = opener;
                close();
                back?.focus();
                break;
            }
            case "ArrowDown":
            case "ArrowUp": {
                event.preventDefault();
                const step = event.key === "ArrowDown" ? 1 : -1;
                /** @type {HTMLElement | undefined} */ (items.at((at + step) % items.length))?.focus();
                break;
            }
        }
    });
    // A scroll moves the button out from under its menu.
    document.addEventListener(
        "scroll",
        (event) => {
            if (menu && !(event.target instanceof Node && menu.contains(event.target))) {
                close();
            }
        },
        true,
    );
})();
