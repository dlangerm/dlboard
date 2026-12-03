"""
A picture's enlarged view, for every chart that shows pictures with layers (the image chart, the table chart).

A click on a thumbnail opens the picture in a modal, zoomed and panned with its layers registered to it, with a legend to
show and hide them, its tags, and a download of what is shown. The browser fills it in (`_picture_viewer.js`), and draws
the legend (`_layer_legend.js`) from what the chart's root element says its layers are (`layered_chart_attributes`).
"""

from __future__ import annotations

import json
import typing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from weakref import WeakSet

import dash_mantine_components as dmc
from dash import html
from pydantic import BaseModel

from dlboard._compat import StrEnum
from dlboard.plugins.charts._layers import serve_layered_picture
from dlboard.serve import AssetKind, serve_asset

if typing.TYPE_CHECKING:
    import dash
    from dash.dependencies import Wildcard

DEFAULT_FIT_PIXELS = 1920
"""The longest side, in pixels, the enlarged view's "Fit to" download starts at: a full-HD frame's width."""

_ASSETS: typing.Final = tuple(
    Path(__file__).with_name(name)
    for name in ("_layer_legend.js", "_picture_viewer.js", "_picture_viewer.css")
)
_served: WeakSet[dash.Dash] = WeakSet()


@dataclass(frozen=True)
class ViewerIds:
    """
    The id types of a chart type's enlarged view, `chart` before each: its own callbacks match them, and no other chart's.

    Each is the id of one chart's view (by its `instance`), or a pattern over every one of them.
    """

    chart: str

    def modal(self, instance: str | Wildcard) -> dict[str, str | Wildcard]:
        """The modal, which is open while the view is."""
        return {"type": f"{self.chart}-modal", "instance": instance}

    def picture(self, instance: str | Wildcard) -> dict[str, str | Wildcard]:
        """The picture, whose `src` the browser sets once it has loaded (`_picture_viewer.js`)."""
        return {"type": f"{self.chart}-modal-img", "instance": instance}

    def layers(self, instance: str | Wildcard) -> dict[str, str | Wildcard]:
        """The element the picture's layers are drawn into."""
        return {"type": f"{self.chart}-modal-overlay", "instance": instance}


class LayerDefault(BaseModel, frozen=True, extra="forbid"):
    """How a layer is drawn when the viewer has changed nothing, and what the legend calls it."""

    hidden: bool = False
    opacity: float = 1.0
    label: str


def layered_chart_attributes(
    instance: str, view_key: str, defaults: dict[str, LayerDefault]
) -> dict[str, Any]:
    """
    The attributes of the root element of a chart whose pictures have layers (`_layer_legend.js`), with its `dl-layered-chart` class.

    The chart is found by its `instance`; `defaults` are its layers by key, bottom first; a viewer's changes to them are kept
    under `view_key` (or, with none, for as long as this drawing of the chart lasts).
    """
    return {
        "data-dl-instance": instance,
        "data-dl-view-key": view_key,
        "data-dl-defaults": json.dumps({key: layer.model_dump() for key, layer in defaults.items()}),
    }


class DownloadSize(StrEnum):
    """How big the enlarged view's download is; the value is what the browser is told (`_picture_viewer.js`)."""

    ORIGINAL = "1"
    TWICE = "2"
    FOUR_TIMES = "4"
    EIGHT_TIMES = "8"
    FIT = "fit"
    """The picture's longest side at a number of pixels the viewer types (`DEFAULT_FIT_PIXELS` to begin with)."""
    VIEW = "view"
    """What is on screen: the zoomed and panned area, at the screen's resolution."""

    @property
    def label(self) -> str:
        """What the button for it says."""
        return {self.ORIGINAL: "Original", self.FIT: "Fit to", self.VIEW: "View"}.get(self, f"{self.value}x")

    @property
    def description(self) -> str:
        """What the button for it does, for its tooltip."""
        match self:
            case DownloadSize.ORIGINAL:
                return "Download the picture at its own size"
            case DownloadSize.TWICE | DownloadSize.FOUR_TIMES | DownloadSize.EIGHT_TIMES:
                return f"Download the picture magnified {self.value} times"
            case DownloadSize.FIT:
                return "Download the picture with its longest side at the number of pixels beside this"
            case DownloadSize.VIEW:
                return "Download what is on screen: the area zoomed and panned to"


def _view_button(class_name: str, text: str, title: str, **attributes: str) -> html.Button:
    """A button of the enlarged view, which the browser handles (`_picture_viewer.js`)."""
    return html.Button(
        text,
        className=class_name,
        title=title,
        type="button",
        **cast("dict[str, Any]", {"aria-label": title, **attributes}),
    )


def _download_choices() -> html.Span:
    """
    Download, which offers its sizes on being pointed at: the choice is the click, with no menu to open first.

    Each button downloads the picture with the layers shown and their legend, as a PNG. "Fit to" is followed by the
    number of pixels for the picture's longest side, which the viewer can type.
    """
    buttons = {
        size: _view_button(
            "dl-view-download-choice", size.label, size.description, **{"data-dl-download": size}
        )
        for size in DownloadSize
    }
    fit_to = html.Span(
        [
            buttons[DownloadSize.FIT],
            dmc.NumberInput(
                value=DEFAULT_FIT_PIXELS,
                min=1,
                step=1,
                allowDecimal=False,
                allowNegative=False,
                clampBehavior="strict",
                hideControls=True,
                size="xs",
                w=72,
                classNames={"input": "dl-view-download-pixels"},
                **{"aria-label": "Pixels along the picture's longest side"},
            ),
            "px",
        ],
        className="dl-view-download-fit",
    )
    return html.Span(
        [
            html.Span(
                [fit_to if size is DownloadSize.FIT else button for size, button in buttons.items()],
                className="dl-view-download-choices",
            ),
            html.Span("Download", className="dl-view-download-label", tabIndex=0),
        ],
        className="dl-view-download",
    )


def enlarged_view(ids: ViewerIds, instance: str, title: str, *, has_legend: bool, steps: bool) -> dmc.Modal:
    """
    The enlarged view of a picture of the chart `instance`, opened by clicking a thumbnail.

    The title (`title`, the run with its color, where it was logged) and a download button are the modal's header; the body
    is the picture's tags as a table beside the picture, which is zoomed and panned, with the legend of its layers if
    `has_legend`. A chart with `steps` has buttons to step back and forward and a timeline to scrub along. The browser fills
    in what is particular to the picture on show (`_picture_viewer.js`).
    """
    at = cast("dict[str, Any]", {"data-dl-instance": instance})
    return dmc.Modal(
        id=ids.modal(instance),
        opened=False,
        size="90%",
        centered=True,
        # Kept in the page while closed, so the browser can draw the picture's layers into it at once.
        keepMounted=True,
        title=html.Span(
            [
                html.Span(title, className="dl-view-chart"),
                html.Span(className="dl-view-run"),
                html.Span(className="dl-view-step"),
                _download_choices(),
            ],
            className="dl-view-title",
            **at,
        ),
        children=[
            html.Div(
                [
                    html.Div(className="dl-view-tags", **at),
                    html.Div(
                        [
                            # The picture and its layers, which the browser moves and scales together to zoom and pan.
                            # fit="contain" in a box of the viewer's size scales a small image up (rather than showing it
                            # as a speck) and a large one down to fit.
                            html.Div(
                                [
                                    dmc.Image(
                                        id=ids.picture(instance),
                                        fit="contain",
                                        h="100%",
                                        w="100%",
                                        style={"imageRendering": "pixelated"},
                                        # Zoomed into, so a mask over it is made at its full size (`_layered_picture.js`).
                                        attributes={"root": {"data-dl-zoomable": ""}},
                                    ),
                                    # What the browser draws the picture's layers into (`_layer_legend.js`).
                                    html.Div(
                                        id=ids.layers(instance), className="dl-image-series-overlay", **at
                                    ),
                                ],
                                className="dl-zoom-content",
                            ),
                            # The legend of the layers: filled in by the browser from the picture's own, since only it
                            # knows what the files hold (the classes of a mask, the labels of shapes).
                            *([html.Div(className="dl-layer-legend", **at)] if has_legend else []),
                            html.Div(className="dl-zoom-controls"),
                            *(
                                [
                                    _view_button(
                                        "dl-view-nav dl-view-prev", "<", "Previous step (left arrow)"
                                    ),
                                    _view_button("dl-view-nav dl-view-next", ">", "Next step (right arrow)"),
                                ]
                                if steps
                                else []
                            ),
                        ],
                        className="dl-image-series-viewer",
                        # With the picture's id, which the browser sets the `src` of once it has loaded.
                        **cast(
                            "dict[str, Any]", {**at, "data-dl-picture": json.dumps(ids.picture(instance))}
                        ),
                    ),
                ],
                className="dl-view-main",
            ),
            *([html.Div(className="dl-view-timeline", **at)] if steps else []),
        ],
    )


def serve_picture_viewer(app: dash.Dash) -> None:
    """Serve the scripts and stylesheet of the enlarged view and the legend, with the layers', once for `app`."""
    serve_layered_picture(app)
    if app in _served:
        return
    _served.add(app)
    for path in _ASSETS:
        kind = AssetKind.STYLESHEET if path.suffix == ".css" else AssetKind.SCRIPT
        serve_asset(app, kind, path.name, path.read_bytes())
