"""
Thumbnails of logged pictures, made once, for the charts that draw a picture small (#783).

A chart of thumbnails used to fetch and decode every picture at its full size to draw it a few hundred pixels wide: for
1536 px pictures, 44 times the pixels it drew, and megabytes a picture over the network. The blob writer makes a
thumbnail as it writes a picture (`BlobArtifactStore`), and a custodian task makes one for a picture logged before
(`thumbnail_backfill`). It is stored beside its picture, at a ref derived from the picture's (`thumbnail_ref`), and the
artifact says it has one (`Artifact.has_thumbnail`), so the download route serves it without looking for it first.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final

from PIL import Image, UnidentifiedImageError
from pydantic import AnyUrl

if TYPE_CHECKING:
    from pathlib import Path

THUMBNAIL_SIDE: Final = 512
"""A thumbnail's longest side, in pixels: twice the widest a chart draws one (at a high-density screen's 2x), at most."""

_QUALITY: Final = 80
"""WebP's quality: past it a thumbnail grows without looking any different at the size it is drawn."""

_PICTURE_SUFFIXES: Final = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})
"""The pictures a thumbnail is made of, by the name they were logged under: what a browser draws as an image."""


def thumbnail_ref(ref: AnyUrl | str) -> AnyUrl:
    """Where the thumbnail of the picture at `ref` is: beside it, in the same backend, whatever that is."""
    return AnyUrl(f"{ref}.thumb.webp")


def is_picture(fname: str) -> bool:
    """Whether an artifact logged as `fname` is a picture a thumbnail could be made of."""
    return PurePosixPath(fname).suffix.lower() in _PICTURE_SUFFIXES


def make_thumbnail(picture: Path, thumbnail: Path) -> bool:
    """
    Write `picture`'s thumbnail to `thumbnail`: a WebP no wider or taller than `THUMBNAIL_SIDE`, its alpha kept.

    `False`, writing nothing, for a picture no bigger than a thumbnail (it would gain nothing) or one Pillow cannot read
    (a picture too large to be safe to decode, a file named like a picture that is not one): it is then shown as it is.
    """
    try:
        with Image.open(picture) as image:
            if max(image.size) <= THUMBNAIL_SIDE:
                return False
            # A JPEG decodes at a fraction of its size, much faster, when that is all that is wanted.
            image.draft("RGB", (THUMBNAIL_SIDE, THUMBNAIL_SIDE))
            small = image.convert("RGBA" if _has_alpha(image) else "RGB")
            small.thumbnail((THUMBNAIL_SIDE, THUMBNAIL_SIDE), Image.Resampling.LANCZOS)
            small.save(thumbnail, "WEBP", quality=_QUALITY)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError):
        thumbnail.unlink(missing_ok=True)
        return False
    return True


def _has_alpha(image: Image.Image) -> bool:
    return image.mode in {"RGBA", "LA", "PA"} or (image.mode == "P" and "transparency" in image.info)
