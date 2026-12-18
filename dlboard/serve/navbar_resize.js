// Drag-to-resize for the app navbar. Mantine's AppShell sizes the navbar, and offsets the page beside it, from CSS variables
// it sets from a Python-controlled prop; a live drag needs pixel-by-pixel feedback with no round trip per frame, so this
// sets those same variables on the shell while dragging, and only reports the final width back to Dash (via `set_props`,
// Dash 4.4+) once the drag ends, which is what persists it to the `navbar-width-store` `dcc.Store`. The navbar and the
// page move together, so neither covers the other nor leaves a gap mid-drag.
(() => {
    const { min: MIN_WIDTH, max_share: MAX_SHARE } = window.dlNavbarWidth;
    const VARIABLES = ["--app-shell-navbar-width", "--app-shell-navbar-offset"];
    /** How many frames a dropped width waits for Mantine to take it over before the drag lets go of it anyway. */
    const HANDOVER_FRAMES = 60;

    /** @param {number} width */
    const clamp = (width) => Math.floor(Math.max(MIN_WIDTH, Math.min(window.innerWidth * MAX_SHARE, width)));

    /** The navbar's width as Mantine sets it, on the document, from the AppShell's `navbar` prop. */
    const mantineWidth = () => getComputedStyle(document.documentElement).getPropertyValue(VARIABLES[0]);

    document.addEventListener("mousedown", (event) => {
        const handle = window.dlDom.closest(event.target, "#navbar-resize-handle");
        const navbar = document.getElementById("navbar");
        const shell = document.getElementById("appshell");
        if (!handle || !navbar || !shell) {
            return;
        }
        event.preventDefault();
        document.body.style.cursor = "col-resize";
        document.body.style.userSelect = "none";
        const before = mantineWidth();
        let width = clamp(navbar.getBoundingClientRect().width);

        /** @param {MouseEvent} moveEvent */
        const onMove = (moveEvent) => {
            width = clamp(moveEvent.clientX);
            for (const variable of VARIABLES) {
                shell.style.setProperty(variable, `${width}px`);
            }
        };

        const onUp = () => {
            document.removeEventListener("mousemove", onMove);
            document.removeEventListener("mouseup", onUp);
            document.body.style.cursor = "";
            document.body.style.userSelect = "";
            window.dash_clientside.set_props("navbar-width-store", { data: width });
            // Mantine takes the dropped width over a render or two later: the drag's stays until it has, so nothing jumps.
            let frames = HANDOVER_FRAMES;
            const handOver = () => {
                frames -= 1;
                if (mantineWidth() === before && frames > 0) {
                    requestAnimationFrame(handOver);
                    return;
                }
                for (const variable of VARIABLES) {
                    shell.style.removeProperty(variable);
                }
            };
            requestAnimationFrame(handOver);
        };

        document.addEventListener("mousemove", onMove);
        document.addEventListener("mouseup", onUp);
    });
})();
