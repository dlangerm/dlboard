// The button of a pin's notice that compares every run pinned in its colour (`_row_pins.py`). A notice is drawn by Mantine
// outside the layout Dash wires callbacks to, so a click on its button is heard here, and written to the run list's request
// store (named by the button) as the bar's own buttons write theirs.
(() => {
    document.addEventListener("click", (event) => {
        const button = window.dlDom.closest(event.target, "[data-dl-compare-pins]");
        if (button instanceof HTMLElement && button.dataset.dlRequestStore) {
            window.dash_clientside.set_props(button.dataset.dlRequestStore, {
                data: {
                    action: "compare_pins",
                    color: button.dataset.dlComparePins,
                    run_ids: [],
                    at: Date.now(),
                },
            });
        }
    });
})();
