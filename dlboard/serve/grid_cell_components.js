// Cell components for the ag-grid tables a chart's settings are edited in
// (`serve/_pages/_experiment/_chart_settings_form.py`), registered through dash-ag-grid's component functions: a column def
// names one as `"cellRenderer"` or `"cellEditor"` and gives it its `cellRendererParams` / `cellEditorParams`.
window.dashAgGridComponentFunctions = window.dashAgGridComponentFunctions || {};

const h = React.createElement;

/**
 * A slider across a number's whole range, always shown in its cell (`min`, `max`, `step`, and the `fallback` a blank cell
 * stands for): dragging it sets the cell's value, so there is no editing mode to enter.
 * @param {AgGridCellProps<number | null> & { min: number, max: number, step: number, fallback: number }} props
 */
window.dashAgGridComponentFunctions.DlboardSlider = (props) => {
    const { min, max, step, fallback } = props;
    const stored = props.value ?? fallback;
    // Where the thumb is while it is dragged, which leads the stored value by a render. Dropped once that catches up or
    // changes under the cell (a reused cell is handed another row's value), so the thumb is never left where it was.
    const [dragged, setDragged] = React.useState(/** @type {number | null} */ (null));
    React.useEffect(() => setDragged(null), [stored]);
    const value = dragged ?? stored;
    return h(
        "div",
        { style: { display: "flex", alignItems: "center", gap: "0.5rem", height: "100%" } },
        h("input", {
            type: "range",
            min,
            max,
            step,
            value,
            style: { flex: 1, minWidth: 0 },
            onChange: (event) => {
                const next = Number(event.target.value);
                setDragged(next);
                props.node.setDataValue(props.column.getColId(), next);
            },
        }),
        h("span", { style: { minWidth: "2.5rem", textAlign: "right" } }, value),
    );
};

/**
 * A few choices shown side by side in the cell, the current one marked, always there: one click on another sets it, so
 * there is no editing mode to enter and no list to open (`choices`, and the `fallback` a blank cell stands for).
 * @param {AgGridCellProps<string | null> & { choices: string[], fallback: string }} props
 */
window.dashAgGridComponentFunctions.DlboardChoice = (props) => {
    const { choices, fallback } = props;
    const value = props.value ?? fallback;
    return h(
        "div",
        { className: "dl-choice", role: "radiogroup" },
        choices.map((choice) =>
            h(
                "button",
                {
                    key: choice,
                    type: "button",
                    role: "radio",
                    "aria-checked": String(choice === value),
                    className: "dl-choice-option",
                    onClick: () => props.node.setDataValue(props.column.getColId(), choice),
                },
                choice,
            ),
        ),
    );
};

// A text cell that suggests as it is typed in (`options`): the names that contain what is typed, to pick with the mouse or
// the arrow keys. Anything can still be typed, as a name that is not there yet is a name too.
/**
 * @param {{ value: string | null, options: string[], onValueChange?: (value: string) => void, stopEditing: () => void }} props
 *     ag-grid's editor props, and the `options` to suggest.
 * @param {React.ForwardedRef<{ getValue: () => string }>} ref What ag-grid reads the edited value from.
 */
const DlboardKeyPicker = (props, ref) => {
    const [text, setText] = React.useState(props.value ?? "");
    const [active, setActive] = React.useState(-1);
    const latest = React.useRef(text);
    const matches = props.options
        .filter((option) => option.toLowerCase().includes(text.toLowerCase()))
        .slice(0, 50);
    /** @param {string} next */
    const choose = (next) => {
        latest.current = next;
        setText(next);
        if (props.onValueChange) {
            props.onValueChange(next);
        }
        props.stopEditing();
    };
    React.useImperativeHandle(ref, () => ({ getValue: () => latest.current }));
    const list = React.useRef(/** @type {HTMLDivElement | null} */ (null));
    React.useEffect(() => {
        // The arrow keys can move past what is in view.
        list.current?.querySelector("[data-active]")?.scrollIntoView({ block: "nearest" });
    }, [active]);
    return h(
        "div",
        { className: "dl-key-picker" },
        h("input", {
            className: "dl-key-picker-input",
            value: text,
            autoFocus: true,
            placeholder: "Type a name, or pick one",
            onChange: (event) => {
                latest.current = event.target.value;
                setText(event.target.value);
                setActive(-1);
                if (props.onValueChange) {
                    props.onValueChange(event.target.value);
                }
            },
            onKeyDown: (event) => {
                if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                    event.preventDefault();
                    event.stopPropagation();
                    const step = event.key === "ArrowDown" ? 1 : -1;
                    // With none active, down takes the first and up the last.
                    const from = active < 0 && step < 0 ? matches.length : active;
                    setActive((from + step + matches.length) % Math.max(matches.length, 1));
                } else if (event.key === "Enter" && matches[active] !== undefined) {
                    event.preventDefault();
                    event.stopPropagation();
                    choose(matches[active]);
                }
            },
        }),
        matches.length > 0
            ? h(
                  "div",
                  { className: "dl-key-picker-options", ref: list },
                  matches.map((option, index) =>
                      h(
                          "div",
                          {
                              key: option,
                              className: "dl-key-picker-option",
                              "data-active": index === active ? "" : undefined,
                              // `mousedown`, not `click`: the editor would lose focus, and stop, before a click landed.
                              onMouseDown: (/** @type {React.MouseEvent} */ event) => {
                                  event.preventDefault();
                                  choose(option);
                              },
                              onMouseEnter: () => setActive(index),
                          },
                          option,
                      ),
                  ),
              )
            : text &&
                  h(
                      "div",
                      { className: "dl-key-picker-empty" },
                      "Nothing logged matches; this name is used as typed",
                  ),
    );
};
window.dashAgGridComponentFunctions.DlboardKeyPicker = React.forwardRef(DlboardKeyPicker);

/**
 * An eye for a run: open if the run is drawn in the charts (`value`), closed if not. A click hands the request to draw it,
 * or to hide it if it is drawn, to `setData`, which the grid reports as `cellRendererData` for the page to act on.
 * @param {AgGridCellProps<boolean | null, { run_id: number }>} props
 */
window.dashAgGridComponentFunctions.DlboardEye = (props) => {
    const drawn = Boolean(props.value);
    return h("span", {
        className: `dl-icon dl-eye ${drawn ? "dl-icon-eye" : "dl-icon-eye-off"}`,
        role: "button",
        "aria-label": drawn ? "Hide this run" : "Show this run",
        onClick: () => props.setData({ action: drawn ? "hide" : "draw", run_ids: [props.data.run_id] }),
    });
};

/**
 * A run's name as a link to the run (`_href` of its row): the experiment page with just that run drawn. A plain click goes
 * there without a page load, as the app's own links do; a click with a modifier key is left to the browser (a new tab).
 * @param {AgGridCellProps<string, { _href: string, _experiment?: string, _tags?: string[], _kept?: boolean }>} props
 */
window.dashAgGridComponentFunctions.DlboardRunLink = (props) => {
    // A list of runs of several experiments (`_experiment` of a row) says whose each is after its name, dimmed.
    const experiment = props.data._experiment;
    // The run's tags (`_tags` of its row) follow its name, in the project's order.
    const tags = props.data._tags || [];
    // Its whole name and tags, which a narrow column cuts off: shown by the page's one floating hint (`serve/hint.js`).
    const hint = [props.value, ...(experiment ? [experiment] : []), ...tags].join(" \u00b7 ");
    return h(
        "a",
        {
            href: props.data._href,
            className: "dl-run-link",
            "data-dl-hint": hint,
            onClick: (event) => {
                if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey) {
                    return;
                }
                event.preventDefault();
                window.dlUrl.go(props.data._href);
            },
        },
        props.value,
        // A kept run: retention never deletes it (`_kept` of its row).
        props.data._kept
            ? h("span", {
                  className: "dl-icon dl-icon-lock dl-run-kept",
                  role: "img",
                  "aria-label": "Kept",
                  title: "Kept: no retention policy deletes it",
              })
            : null,
        ...tags.map((tag) => h("span", { key: tag, className: "dl-run-tag" }, tag)),
        experiment ? h("span", { className: "dl-run-experiment" }, experiment) : null,
    );
};

/**
 * What a run's pins are drawn on: one pin, filled with the colours the run is pinned in (a wheel of them if there are
 * several).
 * @param {PinCell[]} pins
 */
const pinFill = (pins) =>
    pins.length === 1
        ? { backgroundColor: pins[0].css }
        : {
              background: `conic-gradient(${pins
                  .map((pin, i) => `${pin.css} ${i / pins.length}turn ${(i + 1) / pins.length}turn`)
                  .join(", ")})`,
          };

/**
 * The colours a run can be pinned in, to toggle. A colour you pinned the run in is filled and one you did not is not; a
 * colour someone else pinned is marked, and its tooltip says who. Closes on a click outside it, or Escape.
 * @param {{
 *     colors: { color: string, css: string }[],
 *     pins: PinCell[],
 *     anchor: HTMLElement,
 *     onToggle: (color: string, pinned: boolean) => void,
 *     onClose: () => void,
 * }} props
 */
const DlboardPinEditor = (props) => {
    const { colors, pins, anchor, onToggle, onClose } = props;
    React.useEffect(() => {
        /** @param {MouseEvent} event */
        const away = (event) => {
            const on = event.target instanceof Element ? event.target : null;
            if (!on?.closest(".dl-pin-editor") && !anchor.contains(on)) {
                onClose();
            }
        };
        /** @param {KeyboardEvent} event */
        const onEscape = (event) => event.key === "Escape" && onClose();
        document.addEventListener("mousedown", away);
        document.addEventListener("keydown", onEscape);
        return () => {
            document.removeEventListener("mousedown", away);
            document.removeEventListener("keydown", onEscape);
        };
    }, [anchor, onClose]);
    const box = anchor.getBoundingClientRect();
    return ReactDOM.createPortal(
        h(
            "div",
            {
                className: "dl-pin-editor",
                style: { top: box.bottom + 4, left: Math.max(box.left - 60, 4) },
                // A portal's events bubble through the React tree, to the cell it opened from, which would toggle it shut again.
                onClick: (/** @type {React.MouseEvent} */ event) => event.stopPropagation(),
            },
            colors.map(({ color, css }) => {
                const held = pins.find((pin) => pin.color === color);
                return h("button", {
                    key: color,
                    type: "button",
                    "aria-label": `Pin ${color}`,
                    "aria-pressed": String(Boolean(held?.mine)),
                    title: held ? held.who.join(", ") : undefined,
                    className: `dl-pin-toggle${held?.mine ? " dl-pin-mine" : ""}${held && !held.mine ? " dl-pin-others" : ""}`,
                    onClick: () => onToggle(color, !held?.mine),
                    children: h("span", {
                        className: "dl-icon dl-icon-pin",
                        style: { backgroundColor: css },
                    }),
                });
            }),
        ),
        document.body,
    );
};

// The pins on a run (`value`, a `PinCell` for each colour): one pin filled with them all. A click opens the editor to pin the run
// in other colours, or take your pin back. The editor hands its choice to `setData`, which the grid reports as
// `cellRendererData` for the page to act on. A run with none shows a faint pin when its row is hovered, to say the cell is the
// place to click.
// Which run's editor is open. A change to a run's pins refreshes its cell, which draws the cell again from scratch, so the editor
// being open cannot be the cell's own state: it would close at every pin.
/** @type {number | null} */
let pinEditorOpenFor = null;

/** @param {AgGridCellProps<PinCell[] | null, { run_id: number }> & { colors: { color: string, css: string }[] }} props */
window.dashAgGridComponentFunctions.DlboardPins = (props) => {
    const pins = props.value ?? [];
    const runId = props.data.run_id;
    const [open, setOpenState] = React.useState(pinEditorOpenFor === runId);
    const [, drawn] = React.useState(false);
    const anchor = React.useRef(/** @type {HTMLDivElement | null} */ (null));
    /** @param {boolean} next */
    const setOpen = (next) => {
        pinEditorOpenFor = next ? runId : pinEditorOpenFor === runId ? null : pinEditorOpenFor;
        setOpenState(next);
    };
    // The editor is placed by the cell it opens from, which exists once this has been drawn.
    React.useEffect(() => drawn(true), []);
    return h(
        "div",
        {
            className: "dl-pins",
            ref: anchor,
            role: "button",
            "aria-label": pins.length ? `Pinned ${pins.map((pin) => pin.color).join(", ")}` : "Pin this run",
            onClick: () => setOpen(!open),
        },
        h("span", {
            className: `dl-icon dl-icon-pin${pins.length ? "" : " dl-pin-ghost"}`,
            style: pins.length ? pinFill(pins) : undefined,
        }),
        open && anchor.current
            ? h(DlboardPinEditor, {
                  colors: props.colors,
                  pins,
                  anchor: anchor.current,
                  onClose: () => setOpen(false),
                  onToggle: (color, pinned) =>
                      props.setData({
                          action: pinned ? "pin" : "unpin",
                          color,
                          run_ids: [props.data.run_id],
                      }),
              })
            : null,
    );
};

/**
 * A run's pins in its tooltip: a pin in each colour and who pinned it in that colour. ag-grid draws the column header's hint
 * with this too, handing it the hint's text, which is shown as it is.
 * @param {{ value: PinCell[] | string | null }} props
 */
window.dashAgGridComponentFunctions.DlboardPinsTooltip = (props) =>
    h(
        "div",
        { className: "dl-pins-tooltip" },
        typeof props.value === "string"
            ? props.value
            : (props.value ?? []).map((pin) =>
                  h(
                      "div",
                      { key: pin.color, className: "dl-pins-tooltip-row" },
                      h("span", { className: "dl-icon dl-icon-pin", style: { backgroundColor: pin.css } }),
                      h("span", null, pin.who.join(", ")),
                  ),
              ),
    );
