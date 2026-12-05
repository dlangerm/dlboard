// @ts-check
// Drag-to-resize for the app navbar. Mantine's AppShell drives the navbar's width from a Python-
// controlled prop, but a live drag needs pixel-by-pixel visual feedback with no server round trip
// per frame -- this mutates the navbar element's inline style directly while dragging, and only
// reports the final width back to Dash (via `set_props`, Dash 4.4+) once the drag ends, which is
// what persists it to the `navbar-width-store` `dcc.Store` server-side.
(() => {
    const { min: MIN_WIDTH, max: MAX_WIDTH } = window.dlNavbarWidth;

    /** @param {number} width */
    const clamp = (width) => Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, width));

    document.addEventListener("mousedown", (event) => {
        const handle = event.target instanceof Element && event.target.closest("#navbar-resize-handle");
        const navbar = document.getElementById("navbar");
        if (!handle || !navbar) {
            return;
        }
        event.preventDefault();
        document.body.style.cursor = "col-resize";
        document.body.style.userSelect = "none";

        /** @param {MouseEvent} moveEvent */
        const onMove = (moveEvent) => {
            navbar.style.width = `${clamp(moveEvent.clientX)}px`;
        };

        const onUp = () => {
            document.removeEventListener("mousemove", onMove);
            document.removeEventListener("mouseup", onUp);
            document.body.style.cursor = "";
            document.body.style.userSelect = "";
            const width = clamp(
                Number.parseInt(navbar.style.width, 10) || navbar.getBoundingClientRect().width,
            );
            window.dash_clientside.set_props("navbar-width-store", { data: width });
        };

        document.addEventListener("mousemove", onMove);
        document.addEventListener("mouseup", onUp);
    });
})();
