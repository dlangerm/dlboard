"""
Wraps a `.js` file for use as a Dash clientside-callback body.

Keeping clientside callback JS in its own file (rather than as a Python string literal) lets it
be linted/formatted by Biome like every other `dlboard/**/*.js` file, and reused across callbacks.
"""

import json
from collections.abc import Mapping
from functools import cached_property
from pathlib import Path

from pydantic import JsonValue


class ClientsideScript:
    """Lazily reads a `.js` file's contents for use as a `Dash.clientside_callback` body."""

    def __init__(self, path: Path) -> None:
        assert path.is_file(), f"clientside script not found: {path}"
        self._path = path

    @cached_property
    def source(self) -> str:
        return self._path.read_text()

    def bind(self, *values: Mapping[str, JsonValue] | JsonValue) -> str:
        """
        The body, called with `values` before the callback's own arguments: for what Python owns and the script needs.

        A URL param's name, say, is its Python reader's (a `UrlState` field's alias): bound in, the script never spells
        it, so the two can't disagree.
        """
        return f"({self.source}).bind(null, {', '.join(json.dumps(value) for value in values)})"
