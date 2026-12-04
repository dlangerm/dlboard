// @ts-check
// A run's console chunk (`console.py`): fetched from its artifact URL and drawn as a terminal would show it. A line that
// is a JSON object (structlog's JSON renderer, say) is drawn with its time, level and message pulled out and the rest
// after them; any other line in its colours (ANSI SGR escapes), as it was last drawn: a progress bar redraws its line
// with `\r`, so only what follows the last one is shown, and every other escape is dropped. The filter narrows the lines
// of this chunk alone: nothing searches more than the chunk.
//
// Only the rows in view (and a few either side) are in the page: a chunk of thousands of lines costs what a screenful
// does. Every row is one `lineHeight` tall, and a line longer than the chart is wide wraps onto as many rows as it takes
// (or, set not to wrap, scrolls sideways): its text is monospace, so how many follows from its length, and which rows are
// in view from how far the text is scrolled. The rows are drawn into the chart's element here, not returned to Dash,
// which would make a component of each: the callback's output only records what was drawn.
/**
 * A line's style, from its SGR escapes: a colour is a palette index under 16, else CSS.
 * @typedef {{
 *     fg: number | string | null,
 *     bg: number | string | null,
 *     bold: boolean,
 *     dim: boolean,
 *     italic: boolean,
 *     underline: boolean,
 *     inverse: boolean,
 * }} TextStyle
 * A chart's list: its elements, its entries, the row each starts on, and which rows are drawn.
 * @typedef {{
 *     sizer: HTMLElement,
 *     lines: HTMLElement,
 *     pending: boolean,
 *     entries: ConsoleEntry[],
 *     url?: string,
 *     wrap?: boolean,
 *     charWidth?: number,
 *     columns: number,
 *     starts: number[],
 *     first: number,
 *     last: number,
 * }} ConsoleList
 */

/**
 * @param {ConsoleShown | null} shown
 * @param {string | null} filter
 * @returns {DashNoUpdate | Promise<string>}
 */
// biome-ignore lint/correctness/noUnusedVariables: read as the body of a Dash clientside_callback
function consoleChunk(shown, filter) {
    // Dash takes the callback's context away as soon as this returns its promise, so it is read first: one output's.
    const outputs = window.dash_clientside.callback_context.outputs_list;
    const output = /** @type {{ id: { instance: string } } | undefined} */ (
        Array.isArray(outputs) ? outputs[0] : outputs
    );
    // On `window` because Dash takes this file as one function expression, with nothing outside it.
    window.dlConsole ??= (() => {
        const cachedChunks = 16;
        const lineHeight = 18; // px: `.dl-console-line`'s height in console.css
        const overscan = 30; // lines drawn either side of the ones in view, so a scroll rarely shows a gap
        const levelKeys = ["level", "levelname", "severity"];
        const messageKeys = ["event", "msg", "message"];
        const timeKeys = ["timestamp", "time", "asctime", "ts"];

        // Fetched chunks by URL, the most recently used last: paging back and forth asks the server for nothing.
        /** @type {Map<string, Promise<string>>} */
        const cache = new Map();
        /** @param {string} url */
        const text = (url) => {
            let body = cache.get(url);
            if (body) {
                cache.delete(url);
            } else {
                body = fetch(url, { credentials: "same-origin" }).then((response) => {
                    if (!response.ok) {
                        throw new Error(`${response.status} fetching ${url}`);
                    }
                    return response.text();
                });
                body.catch(() => cache.delete(url));
            }
            cache.set(url, body);
            for (const oldest of cache.keys()) {
                if (cache.size <= cachedChunks) {
                    break;
                }
                cache.delete(oldest);
            }
            return body;
        };

        // A control sequence (CSI: colours, cursor moves, erasing), an operating system command (a window title, a
        // link), or any other two-character escape.
        const escapes =
            // biome-ignore lint/suspicious/noControlCharactersInRegex: matching terminal escapes is the point
            /\u001b\[([0-?]*)[ -/]*([@-~])|\u001b\][^\u0007\u001b]*(?:\u0007|\u001b\\)|\u001b[@-_]/g;

        // The line as a terminal leaves it: what was drawn after its last carriage return (a line ending `\r\n` is one).
        /** @param {string} raw */
        const settled = (raw) => {
            const line = raw.endsWith("\r") ? raw.replace(/\r+$/, "") : raw;
            return line.slice(line.lastIndexOf("\r") + 1);
        };
        /** @param {string} line */
        const plain = (line) => line.replace(escapes, "");

        /**
         * The 256-colour palette past its first 16: a 6x6x6 cube, then 24 greys.
         * @param {number} n
         */
        const indexed = (n) => {
            if (n < 232) {
                /** @param {number} v */
                const level = (v) => (v === 0 ? 0 : 55 + v * 40);
                const at = n - 16;
                return `rgb(${level(Math.floor(at / 36))}, ${level(Math.floor(at / 6) % 6)}, ${level(at % 6)})`;
            }
            const grey = 8 + (n - 232) * 10;
            return `rgb(${grey}, ${grey}, ${grey})`;
        };
        // A colour an SGR sequence picks at `codes[at]` (38 or 48): `5;n` from the palette, `2;r;g;b` exactly.
        // Returns the colour (a palette index under 16, else CSS) and how many codes it took.
        /**
         * @param {number[]} codes
         * @param {number} at
         * @returns {[number | string | null, number]}
         */
        const extended = (codes, at) => {
            if (codes[at + 1] === 5 && codes[at + 2] !== undefined) {
                const n = codes[at + 2];
                return [n < 16 ? n : indexed(n), 2];
            }
            if (codes[at + 1] === 2 && codes[at + 4] !== undefined) {
                return [`rgb(${codes[at + 2]}, ${codes[at + 3]}, ${codes[at + 4]})`, 4];
            }
            return [null, 0];
        };
        /** @type {TextStyle} */
        const plainStyle = {
            fg: null,
            bg: null,
            bold: false,
            dim: false,
            italic: false,
            underline: false,
            inverse: false,
        };
        /**
         * @param {TextStyle} style
         * @param {string} params
         * @returns {TextStyle}
         */
        const restyled = (style, params) => {
            const next = { ...style };
            const codes = params === "" ? [0] : params.split(";").map((code) => Number(code || 0));
            for (let at = 0; at < codes.length; at++) {
                const code = codes[at];
                if (code === 0) {
                    Object.assign(next, plainStyle);
                } else if (code === 1 || code === 2 || code === 3 || code === 4 || code === 7) {
                    next[
                        /** @type {const} */ ({
                            1: "bold",
                            2: "dim",
                            3: "italic",
                            4: "underline",
                            7: "inverse",
                        })[code]
                    ] = true;
                } else if (code === 22) {
                    next.bold = false;
                    next.dim = false;
                } else if (code === 23 || code === 24 || code === 27) {
                    next[/** @type {const} */ ({ 23: "italic", 24: "underline", 27: "inverse" })[code]] =
                        false;
                } else if (code >= 30 && code <= 37) {
                    next.fg = code - 30;
                } else if (code >= 90 && code <= 97) {
                    next.fg = code - 90 + 8;
                } else if (code >= 40 && code <= 47) {
                    next.bg = code - 40;
                } else if (code >= 100 && code <= 107) {
                    next.bg = code - 100 + 8;
                } else if (code === 39) {
                    next.fg = null;
                } else if (code === 49) {
                    next.bg = null;
                } else if (code === 38 || code === 48) {
                    const [colour, took] = extended(codes, at);
                    next[code === 38 ? "fg" : "bg"] = colour;
                    at += took;
                }
            }
            return next;
        };

        /**
         * @template {keyof HTMLElementTagNameMap} K
         * @param {K} tag
         * @param {string} className
         * @param {string} [content]
         * @returns {HTMLElementTagNameMap[K]}
         */
        const element = (tag, className, content) => {
            const el = document.createElement(tag);
            el.className = className;
            if (content !== undefined) {
                el.textContent = content; // never as HTML: a run prints whatever it likes
            }
            return el;
        };
        // A run of text in `style`: a palette colour by class, so it follows the theme; any other inline.
        /**
         * @param {string} content
         * @param {TextStyle} style
         */
        const styled = (content, style) => {
            const [fg, bg] = style.inverse ? [style.bg, style.fg] : [style.fg, style.bg];
            const classes = [
                .../** @type {const} */ (["bold", "dim", "italic", "underline"])
                    .filter((flag) => style[flag])
                    .map((flag) => `dl-ansi-${flag}`),
                ...(typeof fg === "number" ? [`dl-ansi-fg-${fg}`] : []),
                ...(typeof bg === "number" ? [`dl-ansi-bg-${bg}`] : []),
                ...(style.inverse && fg === null && bg === null ? ["dl-ansi-inverse"] : []),
            ];
            if (classes.length === 0 && typeof fg !== "string" && typeof bg !== "string") {
                return document.createTextNode(content);
            }
            const span = element("span", classes.join(" "), content);
            if (typeof fg === "string") {
                span.style.color = fg;
            }
            if (typeof bg === "string") {
                span.style.backgroundColor = bg;
            }
            return span;
        };
        // A stretch of a line in one style: its characters (code points), and how to draw any part of them, as a row of
        // a wrapped line draws only part of each stretch it crosses.
        /**
         * @param {string} text
         * @param {(part: string) => Node} make
         */
        const run = (text, make) => ({ chars: Array.from(text), make });
        /**
         * @param {string} className
         * @param {string} text
         */
        const spanned = (className, text) => run(text, (part) => element("span", className, part));
        /** @param {string} line */
        const terminalRuns = (line) => {
            /** @type {ConsoleEntryView["runs"]} */
            const runs = [];
            let style = plainStyle;
            let from = 0;
            /** @param {string} text */
            const push = (text) => {
                const at = style;
                runs.push(run(text, (part) => styled(part, at)));
            };
            for (const match of line.matchAll(escapes)) {
                if (match.index > from) {
                    push(line.slice(from, match.index));
                }
                if (match[2] === "m") {
                    style = restyled(style, match[1]);
                }
                from = match.index + match[0].length;
            }
            if (from < line.length) {
                push(line.slice(from));
            }
            return runs;
        };

        /**
         * @param {Record<string, unknown>} record
         * @param {string[]} keys
         */
        const firstOf = (record, keys) =>
            keys.find((key) => record[key] !== undefined && record[key] !== null);
        /** @param {unknown} value */
        const shownValue = (value) => (typeof value === "string" ? value : JSON.stringify(value));
        /**
         * A JSON object's fields, or null for a line that is not one.
         * @param {string} line
         * @returns {Record<string, unknown> | null}
         */
        const record = (line) => {
            if (!line.startsWith("{")) {
                return null;
            }
            try {
                const parsed = JSON.parse(line);
                return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
            } catch {
                return null;
            }
        };
        /**
         * @param {Record<string, unknown>} fields
         * @param {string} line
         * @returns {ConsoleEntryView}
         */
        const recordView = (fields, line) => {
            const [levelKey, messageKey, timeKey] = [levelKeys, messageKeys, timeKeys].map((keys) =>
                firstOf(fields, keys),
            );
            const level = levelKey ? String(fields[levelKey]).toLowerCase() : "";
            const rest = Object.entries(fields)
                .filter(([key]) => key !== levelKey && key !== messageKey && key !== timeKey)
                .map(([key, value]) => `${key}=${shownValue(value)}`)
                .join(" ");
            return {
                className: `dl-console-line dl-console-json dl-console-${level || "none"}`,
                title: line,
                runs: [
                    ...(timeKey ? [spanned("dl-console-time", `${shownValue(fields[timeKey])} `)] : []),
                    ...(level ? [spanned("dl-console-level", `${level.toUpperCase()} `)] : []),
                    spanned("dl-console-message", messageKey ? shownValue(fields[messageKey]) : ""),
                    ...(rest ? [spanned("dl-console-rest", ` ${rest}`)] : []),
                ],
            };
        };
        // How an entry of the list is drawn (a line of the chunk, or a notice about it: output dropped, the run's cap
        // reached), and how many characters wide it is: worked out once, the first time it is drawn or laid out.
        /**
         * @param {ConsoleEntry} entry
         * @returns {ConsoleEntryView & { width: number }}
         */
        const viewOf = (entry) => {
            if (entry.view?.width === undefined) {
                const line = entry.line ?? "";
                const fields = entry.notice ? null : record(line);
                /** @type {ConsoleEntryView} */
                const view = entry.notice
                    ? {
                          className: "dl-console-line dl-console-notice",
                          runs: [run(entry.notice, (part) => document.createTextNode(part))],
                      }
                    : fields === null
                      ? { className: "dl-console-line", runs: terminalRuns(line) }
                      : recordView(fields, line);
                entry.view = {
                    ...view,
                    width: view.runs.reduce((width, { chars }) => width + chars.length, 0),
                };
            }
            return /** @type {ConsoleEntryView & { width: number }} */ (entry.view);
        };
        /**
         * Row `row` of an entry, `columns` characters to a row (all of it on one, when nothing wraps).
         * @param {ConsoleEntryView} view
         * @param {number} row
         * @param {number} columns
         */
        const drawnRow = (view, row, columns) => {
            const div = element("div", view.className);
            if (view.title) {
                div.dataset.dlHint = view.title;
            }
            const from = row && row * columns;
            const to = from + columns;
            let at = 0;
            for (const { chars, make } of view.runs) {
                const start = Math.max(from, at);
                const end = Math.min(to, at + chars.length);
                if (start < end) {
                    div.append(make(chars.slice(start - at, end - at).join("")));
                }
                at += chars.length;
                if (at >= to) {
                    break;
                }
            }
            return div;
        };

        // The chunk's entries in the order printed: what the client said of it at either end (output it dropped before
        // it, the run's cap reached at its end) around its lines.
        /**
         * @param {ConsoleShown["tags"]} tags
         * @param {string[]} lines
         * @returns {ConsoleEntry[]}
         */
        const entries = (tags, lines) => [
            ...(tags?.dropped_chars
                ? [{ notice: `${tags.dropped_chars} characters were dropped before this` }]
                : []),
            ...lines.map((line) => ({ line })),
            ...(tags?.capped
                ? [{ notice: "The run's capture limit was reached here; nothing later is kept" }]
                : []),
        ];

        // Where the chunk on show is among its run's: "Chunk 3 of 40", and which end it is at.
        /** @param {ConsoleShown} shown */
        const position = (shown) => {
            const count = shown.last_step - shown.first_step + 1;
            const at = shown.step - shown.first_step + 1;
            const end = count === 1 ? "" : { [count]: " (newest)", 1: " (oldest)" }[at] || "";
            return `Chunk ${at} of ${count}${end}`;
        };

        // Each chart's list, by its element: the entries, the row each starts on (`starts`, one more than there are
        // entries: the last is how many rows there are), and which rows are drawn.
        /** @type {WeakMap<HTMLElement, ConsoleList>} */
        const lists = new WeakMap();
        // How many characters fit across the chart: its text is monospace, so how many rows a line wraps onto follows
        // from how long it is, and a row is a line of its own, as tall as any. Unbounded when lines don't wrap, or the
        // chart is hidden (it is laid out again when it is shown).
        /**
         * @param {HTMLElement} root
         * @param {ConsoleList} list
         */
        const columnsOf = (root, list) => {
            if (!list.wrap || root.clientWidth === 0) {
                return Number.POSITIVE_INFINITY;
            }
            if (!list.charWidth) {
                const probe = element("span", "", "0".repeat(100));
                Object.assign(probe.style, { position: "absolute", visibility: "hidden" });
                list.lines.append(probe);
                list.charWidth = probe.getBoundingClientRect().width / 100;
                probe.remove();
            }
            const padding = 2 * Number.parseFloat(getComputedStyle(list.lines).paddingLeft);
            return list.charWidth
                ? Math.max(20, Math.floor((root.clientWidth - padding) / list.charWidth))
                : Number.POSITIVE_INFINITY;
        };
        /**
         * @param {HTMLElement} root
         * @param {ConsoleList} list
         */
        const layout = (root, list) => {
            const columns = columnsOf(root, list);
            let rows = 0;
            const starts = [rows];
            for (const entry of list.entries) {
                rows += Math.max(1, Number.isFinite(columns) ? Math.ceil(viewOf(entry).width / columns) : 1);
                starts.push(rows);
            }
            Object.assign(list, { columns, starts, first: -1, last: -1 });
            list.sizer.style.height = `${rows * lineHeight}px`;
        };
        /**
         * The entry that row `row` is part of.
         * @param {number[]} starts
         * @param {number} row
         */
        const entryAt = (starts, row) => {
            let [low, high] = [0, Math.max(0, starts.length - 2)];
            while (low < high) {
                const middle = Math.ceil((low + high) / 2);
                [low, high] = starts[middle] <= row ? [middle, high] : [low, middle - 1];
            }
            return low;
        };
        /** @param {HTMLElement} root */
        const drawWindow = (root) => {
            const list = lists.get(root);
            if (!list) {
                return;
            }
            const first = Math.max(0, Math.floor(root.scrollTop / lineHeight) - overscan);
            const last = Math.min(
                list.starts[list.starts.length - 1],
                Math.ceil((root.scrollTop + root.clientHeight) / lineHeight) + overscan,
            );
            if (first === list.first && last === list.last) {
                return;
            }
            Object.assign(list, { first, last });
            const rows = [];
            for (
                let at = entryAt(list.starts, first);
                at < list.entries.length && list.starts[at] < last;
                at++
            ) {
                const start = list.starts[at];
                for (let row = Math.max(first, start); row < Math.min(last, list.starts[at + 1]); row++) {
                    rows.push(drawnRow(viewOf(list.entries[at]), row - start, list.columns));
                }
            }
            list.lines.style.transform = `translateY(${first * lineHeight}px)`;
            list.lines.replaceChildren(...rows);
        };
        // Draw `entries` from `url`: at the top, or at the end (`atEnd`) when it is a different chunk from the one drawn.
        /**
         * @param {HTMLElement} root
         * @param {ConsoleEntry[]} entries
         */
        const show = (root, entries, url = "", atEnd = false) => {
            let list = lists.get(root);
            if (!list) {
                const sizer = element("div", "dl-console-sizer");
                const lines = element("div", "dl-console-window");
                sizer.append(lines);
                root.replaceChildren(sizer);
                /** @type {ConsoleList} */
                const made = {
                    sizer,
                    lines,
                    pending: false,
                    entries: [],
                    columns: 0,
                    starts: [0],
                    first: -1,
                    last: -1,
                };
                list = made;
                lists.set(root, made);
                root.addEventListener(
                    "scroll",
                    () => {
                        if (!made.pending) {
                            made.pending = true;
                            requestAnimationFrame(() => {
                                made.pending = false;
                                drawWindow(root);
                            });
                        }
                    },
                    { passive: true },
                );
                // Narrowed or widened (the editor docked beside it, a grid's columns, a hidden tab shown): the lines
                // wrap again, and the one at the top stays there.
                new ResizeObserver(() => {
                    if (columnsOf(root, made) === made.columns) {
                        return;
                    }
                    const top = entryAt(made.starts, Math.floor(root.scrollTop / lineHeight));
                    layout(root, made);
                    root.scrollTop = made.starts[top] * lineHeight;
                    drawWindow(root);
                }).observe(root);
            }
            const moved = list.url !== url;
            Object.assign(list, { entries, url, wrap: root.dataset.dlWrap !== "false" });
            layout(root, list);
            root.scrollTop = moved && atEnd ? root.scrollHeight : 0;
            drawWindow(root);
        };

        return { text, settled, plain, entries, position, show };
    })();
    const instance = output && CSS.escape(output.id.instance);
    const root =
        instance &&
        /** @type {HTMLElement | null} */ (
            document.querySelector(`.dl-console[data-dl-instance="${instance}"]`)
        );
    if (!shown?.url || !root) {
        return window.dash_clientside.no_update;
    }
    const view = window.dlConsole;
    const label = document.querySelector(`.dl-console-position[data-dl-instance="${instance}"]`);
    if (label) {
        label.textContent = view.position(shown);
    }
    const needle = (filter ?? "").trim().toLowerCase();
    const drawnAs = `${shown.url} ${needle}`;
    return view
        .text(shown.url)
        .then((body) => {
            const lines = body.split("\n");
            if (lines.at(-1) === "") {
                lines.pop();
            }
            const settled = lines.map(view.settled);
            const kept = needle
                ? settled.filter((line) => view.plain(line).toLowerCase().includes(needle))
                : settled;
            const printed = view.entries(shown.tags, kept);
            // Newest first: the chunk's last line at the top, so reading down goes back in time, as Older does. Paged
            // to by the button that reads on from the end of this chunk (Newer, newest first; Older, oldest first), it
            // opens at its end, where the chunk read before it goes on.
            const newestFirst = root.dataset.dlOrder === "newest_first";
            const atEnd = shown.way === (newestFirst ? "newer" : "older");
            view.show(root, newestFirst ? printed.reverse() : printed, shown.url, atEnd);
            return drawnAs;
        })
        .catch((error) => {
            view.show(root, [{ notice: String(error) }]);
            return drawnAs;
        });
}
