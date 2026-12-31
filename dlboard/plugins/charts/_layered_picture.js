// Draws the layers over a picture, each at its own opacity: an overlay of shapes (a `dlboard.client.artifacts.overlay.Overlay`,
// logged as JSON, masks included) as an SVG, or an image as it is. Both are scaled `contain`, as the picture is, and the
// shapes are fractions of the picture's size that are scaled by its pixel size here, so the layers line up with it at any
// size. Every element is built with DOM calls, never by parsing markup, so a label is only text.
//
// Shared by every chart that shows a picture with its layers (an image chart's thumbnails and enlarged view, a table's
// cells): it knows nothing of the chart around it, which says how each layer is drawn (`styleOf`) and hears of a layer that
// has been drawn, or has failed, through the `dl-layer-drawn` event.
//
// The data was checked where it was made, so none of it is checked again here. What can still go wrong (a layer that
// will not load, a kind this script does not know, a shape that cannot be drawn) is logged with `console.error`, which
// the browser tests fail on, and never stops the rest of the page or the other layers from drawing. A layer that will
// not load, or that this script cannot draw, is marked `data-dl-failed` on its holder, for a legend to say so.
window.dlLayeredPicture = (() => {
    const SVG_NS = "http://www.w3.org/2000/svg";
    const MIN_LABEL_SIZE = 8;
    const LABEL_SIZE_DIVISOR = 32;
    // The mask defaults (`DEFAULT_CLASS_COLORS`, `DEFAULT_MASK_OPACITY` in `overlay.py`), which the server writes ahead of
    // this script, so a mask with no `colors` is drawn in the same palette as the Python that made it.
    const { DEFAULT_CLASS_COLORS, DEFAULT_MASK_OPACITY } = window.dlMaskDefaults;

    /**
     * The color class `id` of `mask` is drawn in, or nothing if it is left see-through (`colors`, else the default palette
     * of `overlay.py`).
     * @param {OverlayMask} mask
     * @param {number} id
     * @returns {string | undefined}
     */
    const classColor = (mask, id) => {
        if (mask.colors) {
            // The colors are keyed by ID, which JSON keeps as a string key: indexing by the number finds it the same.
            return mask.colors[id];
        }
        return id > 0 ? DEFAULT_CLASS_COLORS[(id - 1) % DEFAULT_CLASS_COLORS.length] : undefined;
    };

    /**
     * @param {string} name
     * @param {Record<string, string | number>} attributes
     */
    const element = (name, attributes) => {
        const el = document.createElementNS(SVG_NS, name);
        for (const [key, value] of Object.entries(attributes)) {
            el.setAttribute(key, String(value));
        }
        return el;
    };

    /**
     * A picture's size, and how many pixels a mask over it is made in (`maskPixels`).
     * @typedef {{ width: number, height: number, drawn: { width: number, height: number } }} PictureSize
     * How a shape is outlined: its SVG element, and the point its label goes at.
     * @typedef {{ outline: SVGElement, anchor: number[] }} Outlined
     */

    /**
     * `points` (fractions) as pixels in a picture `width` by `height`.
     * @param {[number, number][]} points
     * @param {PictureSize} size
     */
    const toPixels = (points, { width, height }) => points.map(([x, y]) => [x * width, y * height]);

    /**
     * A line through `points`, closed or not: an SVG `name` (`polyline`, `polygon`), labelled at its first point.
     * @param {string} name
     * @returns {(shape: { points: [number, number][] }, size: PictureSize, style: Record<string, string | number>) => Outlined}
     */
    const throughPoints = (name) => (shape, size, style) => {
        const points = toPixels(shape.points, size);
        const outline = element(name, { points: points.map(([x, y]) => `${x},${y}`).join(" "), ...style });
        return { outline, anchor: points[0] };
    };

    // How far a mask's shape may be from its picture's proportions: a picture scaled down (a thumbnail) rounds its sides.
    const MASK_ASPECT_TOLERANCE = 0.02;
    // The longest side a mask is made at over a picture that is not on screen yet, so has no size to go by.
    const MASK_UNSEEN_SIDE = 512;

    // How many pixels a mask over `picture` is made in: as many as the picture is drawn in on screen (fitted into its box as
    // the picture is, at the screen's resolution), or every one of the mask's over a picture that is zoomed into (marked
    // `data-dl-zoomable`), whose pixels are each seen at full size or larger.
    /** @param {HTMLImageElement} picture */
    const maskPixels = (picture) => {
        if (picture.closest("[data-dl-zoomable]")) {
            return { width: Number.POSITIVE_INFINITY, height: Number.POSITIVE_INFINITY };
        }
        const { naturalWidth: width, naturalHeight: height } = picture;
        const fit = Math.min(picture.clientWidth / width, picture.clientHeight / height);
        const scale = (fit > 0 ? fit : MASK_UNSEEN_SIDE / Math.max(width, height)) * window.devicePixelRatio;
        return { width: Math.ceil(width * scale), height: Math.ceil(height * scale) };
    };

    // A mask (`ImageMask`, `rle`) as a picture, shown by `image` (an SVG `<image>` over the whole picture) once the browser
    // has encoded it: alternating `N, I` pairs, `N` pixels of class `I` each, in row-major order over its `shape`
    // (`[height, width]`), which has the proportions of the picture it is over. A class without a color is left
    // transparent, and the rest are drawn at the mask's opacity.
    //
    // Made `drawn` pixels wide and high (`maskPixels`), not the mask's own size: each of those pixels takes the class of the
    // mask's pixel at its centre, found by walking the runs once, so a mask over a thumbnail costs the thumbnail's pixels,
    // not the picture's (#868). The encoding is done off the main thread, so a page of masks never stops it, and the picture
    // is a blob that lives as long as its layer does (`revokeMasks`).
    /**
     * @param {OverlayMask} mask
     * @param {PictureSize} size
     * @param {{ width: number, height: number }} drawn
     * @param {SVGElement} image
     */
    const maskPicture = (mask, { width, height }, drawn, image) => {
        const [rows, cols] = mask.shape;
        if (Math.abs(rows * width - cols * height) > MASK_ASPECT_TOLERANCE * cols * height) {
            throw new Error(`a mask of shape ${mask.shape} does not cover a ${width} by ${height} picture`);
        }
        const across = Math.max(1, Math.min(cols, drawn.width));
        const down = Math.max(1, Math.min(rows, drawn.height));
        // The mask's row each drawn row takes its pixels from, and the first drawn column at or past each mask column.
        const rowsTaking = new Map();
        for (let y = 0; y < down; y++) {
            const row = Math.floor(((y + 0.5) * rows) / down);
            rowsTaking.set(row, [...(rowsTaking.get(row) ?? []), y]);
        }
        const firstAcross = new Int32Array(cols + 1);
        for (let col = 0, x = 0; col <= cols; col++) {
            while (x < across && Math.floor(((x + 0.5) * cols) / across) < col) {
                x++;
            }
            firstAcross[col] = x;
        }
        const canvas = document.createElement("canvas");
        canvas.width = across;
        canvas.height = down;
        const context = canvas.getContext("2d");
        if (!context) {
            throw new Error("the browser has no 2D canvas to draw a mask with");
        }
        const picture = context.createImageData(across, down);
        const bytes = picture.data;
        const alpha = Math.round((mask.opacity ?? DEFAULT_MASK_OPACITY) * 255);
        let pixel = 0;
        for (let i = 0; i < mask.data.length; i += 2) {
            const color = classColor(mask, mask.data[i + 1]);
            const rgb = color && [1, 3, 5].map((offset) => parseInt(color.slice(offset, offset + 2), 16));
            // A run can go on past the end of its row: each row's part of it is drawn where that row is.
            for (let left = mask.data[i]; left > 0; ) {
                const row = Math.floor(pixel / cols);
                const col = pixel % cols;
                const taken = Math.min(left, cols - col);
                const ys = rgb && rowsTaking.get(row);
                if (ys) {
                    // Written byte by byte: a small array per pixel was the cost of drawing a mask on a large picture.
                    for (const y of ys) {
                        for (
                            let at = (y * across + firstAcross[col]) * 4;
                            at < (y * across + firstAcross[col + taken]) * 4;
                            at += 4
                        ) {
                            bytes[at] = rgb[0];
                            bytes[at + 1] = rgb[1];
                            bytes[at + 2] = rgb[2];
                            bytes[at + 3] = alpha;
                        }
                    }
                }
                pixel += taken;
                left -= taken;
            }
        }
        context.putImageData(picture, 0, 0);
        canvas.toBlob((blob) => {
            if (!blob) {
                console.error("image overlay: a mask could not be encoded as a picture");
            } else if (image.isConnected) {
                image.dlObjectUrl = URL.createObjectURL(blob);
                image.setAttribute("href", image.dlObjectUrl);
            }
            // Otherwise its layer was drawn again while this was being encoded, and nothing wants it.
        });
    };

    /**
     * Frees the picture of every mask drawn under `root`, which is about to be drawn again.
     * @param {HTMLElement} root
     */
    const revokeMasks = (root) => {
        for (const image of root.querySelectorAll("image")) {
            if (image.dlObjectUrl) {
                URL.revokeObjectURL(image.dlObjectUrl);
            }
        }
    };

    // How each kind of shape is outlined: its SVG element, and the point its label goes at.
    /**
     * @type {{
     *     box: (shape: Extract<OverlayShape, { kind: "box" }>, size: PictureSize, style: Record<string, string | number>) => Outlined,
     *     polyline: ReturnType<typeof throughPoints>,
     *     polygon: ReturnType<typeof throughPoints>,
     *     mask: (shape: OverlayMask, size: PictureSize) => Outlined,
     * }}
     */
    const SHAPE_OUTLINES = {
        box: (shape, { width, height }, style) => ({
            outline: element("rect", {
                x: shape.x * width,
                y: shape.y * height,
                width: shape.width * width,
                height: shape.height * height,
                ...style,
            }),
            anchor: [shape.x * width, shape.y * height],
        }),
        polyline: throughPoints("polyline"),
        polygon: throughPoints("polygon"),
        mask: (shape, size) => {
            const outline = element("image", {
                x: 0,
                y: 0,
                width: size.width,
                height: size.height,
                preserveAspectRatio: "none",
            });
            maskPicture(shape, size, size.drawn, outline);
            return { outline, anchor: [0, 0] };
        },
    };

    /**
     * @param {OverlayShape} shape
     * @param {PictureSize} size
     * @param {number} labelSize
     */
    const shapeGroup = (shape, size, labelSize) => {
        const outlineOf =
            /** @type {((shape: OverlayShape, size: PictureSize, style: Record<string, string | number>) => Outlined) | undefined} */ (
                SHAPE_OUTLINES[shape.kind]
            );
        if (!outlineOf) {
            throw new Error(`no outline for a shape of kind "${shape.kind}"`);
        }
        // A mask is drawn in its classes' colors, with no outline color or label of its own.
        const marked = shape.kind === "mask" ? null : shape;
        const style = {
            fill: "none",
            stroke: marked?.color ?? "",
            "stroke-width": 2,
            "vector-effect": "non-scaling-stroke",
        };
        const { outline, anchor } = outlineOf(shape, size, style);
        const group = element("g", {});
        group.append(outline);
        if (marked?.label) {
            const label = element("text", {
                x: anchor[0] + 2,
                y: anchor[1] + labelSize,
                "font-size": labelSize,
                fill: marked.color,
                stroke: "#000000",
                "stroke-width": labelSize / 8,
                "paint-order": "stroke",
            });
            label.textContent = marked.label;
            group.append(label);
        }
        return group;
    };

    /**
     * @param {Overlay} overlay
     * @param {PictureSize} size
     */
    const overlaySvg = (overlay, size) => {
        const labelSize = Math.max(MIN_LABEL_SIZE, size.height / LABEL_SIZE_DIVISOR);
        const svg = element("svg", {
            viewBox: `0 0 ${size.width} ${size.height}`,
            preserveAspectRatio: "xMidYMid meet",
        });
        for (const shape of overlay.shapes) {
            try {
                svg.append(shapeGroup(shape, size, labelSize));
            } catch (error) {
                // One shape that cannot be drawn does not hide the rest.
                console.error("image overlay: a shape was not drawn:", shape, error);
            }
        }
        return svg;
    };

    /**
     * A layer of `holder` that will not load, or cannot be drawn: logged, and marked for the legend, which hears of it.
     * @param {HTMLElement} holder
     * @param {...unknown} problem
     */
    const fail = (holder, ...problem) => {
        console.error(...problem);
        holder.toggleAttribute("data-dl-failed", true);
        holder.dispatchEvent(new CustomEvent("dl-layer-drawn", { bubbles: true }));
    };

    // How each kind of layer is drawn into its `holder`, given the layer (`{url, kind, layer}`) and what the drawing
    // needs of the picture it goes over (`context`: its element and URL, and whether this request is still the latest).
    /**
     * What drawing a layer needs of the picture it goes over.
     * @typedef {{ picture: HTMLImageElement, pictureUrl: string, isCurrent: () => boolean }} LayerContext
     * Each answers with a promise that settles once the layer has loaded, or failed to.
     * @type {Record<string, (holder: HTMLElement, layer: DrawnLayer, context: LayerContext) => Promise<void>>}
     */
    const LAYER_DRAWERS = {
        picture: (holder, { url }) => {
            const img = document.createElement("img");
            img.alt = "";
            holder.append(img);
            return new Promise((settle) => {
                img.onload = () => settle();
                img.onerror = () => {
                    fail(holder, "image overlay: a picture layer did not load:", url);
                    settle();
                };
                img.src = url;
            });
        },
        shapes: (holder, { url }, { picture, pictureUrl, isCurrent }) => {
            const isShown = () =>
                picture.getAttribute("src") === pictureUrl && picture.complete && picture.naturalWidth > 0;
            const size = () => ({
                width: picture.naturalWidth,
                height: picture.naturalHeight,
                drawn: maskPixels(picture),
            });
            /**
             * Draw once the picture is on screen, unless the request is overtaken first.
             * @param {Overlay} overlay
             */
            const draw = (overlay) => {
                if (isShown()) {
                    holder.replaceChildren(overlaySvg(overlay, size()));
                    return;
                }
                const onLoad = () => {
                    if (!isCurrent()) {
                        picture.removeEventListener("load", onLoad);
                    } else if (isShown()) {
                        picture.removeEventListener("load", onLoad);
                        holder.replaceChildren(overlaySvg(overlay, size()));
                    }
                };
                picture.addEventListener("load", onLoad);
            };
            return fetch(url)
                .then((response) => {
                    if (!response.ok) {
                        throw new Error(`answered ${response.status}`);
                    }
                    return response.json();
                })
                .then((overlay) => {
                    if (isCurrent()) {
                        holder.dlClasses = classesOf(overlay);
                        draw(overlay);
                        holder.dispatchEvent(new CustomEvent("dl-layer-drawn", { bubbles: true }));
                    }
                })
                .catch((error) => fail(holder, "image overlay: a shapes layer was not drawn:", url, error));
        },
    };

    // What the layers in a file hold, for the legend: each class of a mask (named if it was, else "class N") and each
    // labelled shape, in its color. Kept apart by layer: a class of the same name in two layers is two classes.
    /**
     * @param {Overlay} overlay
     * @returns {LayerClass[]}
     */
    const classesOf = ({ shapes }) => {
        /** @type {Map<string, string>} */
        const found = new Map();
        for (const shape of shapes) {
            if (shape.kind === "mask") {
                const ids = new Set(shape.data.filter((_, i) => i % 2 === 1));
                for (const id of [...ids].sort((a, b) => a - b)) {
                    const color = classColor(shape, id);
                    if (color) {
                        found.set(shape.classnames?.[id] ?? `class ${id}`, color);
                    }
                }
            } else if (shape.label) {
                found.set(shape.label, shape.color);
            }
        }
        return [...found].map(([label, color]) => ({ label, color }));
    };

    // Shows or hides a layer's holder and sets its opacity. A layer that has never been shown is drawn when it first is, so
    // a hidden layer costs nothing until someone wants it.
    /**
     * @param {HTMLElement} holder
     * @param {LayerStyle} style
     */
    const applyStyle = (holder, style) => {
        holder.hidden = style.hidden;
        holder.style.opacity = String(style.opacity);
        if (!style.hidden && holder.dlDraw) {
            const draw = holder.dlDraw;
            holder.dlDraw = null;
            draw();
        }
    };

    // Draws `layers` (bottom first) over `picture`, which is showing `pictureUrl`, into `layer`. No layers clears it. A
    // layer element remembers the request it was last given, so a request that the slider (or another modal open) has
    // overtaken draws nothing, and the same one is not drawn twice. How each is drawn (`styleOf(name)`: hidden, opacity)
    // is not part of the request: it is applied after, and changing it never draws anything again (`applyStyle`).
    /**
     * @param {HTMLElement} layer
     * @param {HTMLImageElement} picture
     * @param {string} pictureUrl
     * @param {DrawnLayer[]} layers
     * @param {(name: string) => LayerStyle} styleOf
     */
    const show = (layer, picture, pictureUrl, layers, styleOf) => {
        const request = `${pictureUrl} ${JSON.stringify(layers)}`;
        if (layer.dataset.request === request) {
            return;
        }
        layer.dataset.request = request;
        revokeMasks(layer);
        layer.replaceChildren();
        const context = { picture, pictureUrl, isCurrent: () => layer.dataset.request === request };
        for (const spec of layers) {
            // Made in order, before anything has loaded, so the layers stack as they are listed.
            const holder = document.createElement("div");
            holder.className = "dl-image-series-layer";
            holder.dataset.dlLayer = spec.layer;
            layer.append(holder);
            const draw = LAYER_DRAWERS[spec.kind];
            if (!draw) {
                fail(holder, `image overlay: no way to draw a layer of kind "${spec.kind}":`, spec.url);
                continue;
            }
            holder.dlDraw = () =>
                window.dlPictureLoads.queue(holder, picture.parentElement ?? picture, () =>
                    draw(holder, spec, context),
                );
            applyStyle(holder, styleOf(spec.layer));
        }
    };

    return { show, applyStyle };
})();
