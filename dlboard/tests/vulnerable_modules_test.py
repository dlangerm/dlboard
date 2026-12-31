"""
Modules of a dependency that dlboard must not use while they have a known flaw with no release that fixes it.

Each is why a Dependabot alert was dismissed as not used: once a fixed release is the floor, its entry can go.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import dlboard.serve

_PACKAGE = Path(dlboard.serve.__file__).parents[1]


@pytest.mark.parametrize(
    "module",
    [
        # Pillow <= 13.0.0: an integer division over a crafted TIFF crashes the process (Dependabot alert 84).
        "ImageMath",
    ],
)
def test_a_module_with_an_unfixed_flaw_is_never_used(module: str) -> None:
    """Read from the source, not from what is loaded: an import inside a function loads nothing until it is called."""
    sources = [path for path in _PACKAGE.rglob("*.py") if not {"tests", "_tests"} & set(path.parts)]

    assert _PACKAGE / "plugins/data_stores/_thumbnails.py" in sources  # which does use Pillow
    assert [str(path) for path in sources if module in path.read_text()] == []
