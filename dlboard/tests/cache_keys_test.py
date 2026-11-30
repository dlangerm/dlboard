"""uv rebuilds the installed server package when any kind of file it ships changes, not only Python (#869)."""

from __future__ import annotations

import tomllib
from pathlib import Path

from pydantic import BaseModel, Field

import dlboard

_REPO = Path(dlboard.__file__).resolve().parents[1]
_SKIPPED = frozenset({"tests", "_tests", "__pycache__"})
"""What `hatch_build.py` leaves out of the package, and what Python writes as it imports."""


class _Key(BaseModel):
    file: str


class _Uv(BaseModel):
    cache_keys: list[_Key] = Field(alias="cache-keys")


class _Tool(BaseModel):
    uv: _Uv


class _Pyproject(BaseModel):
    """The part of `server/pyproject.toml` this reads."""

    tool: _Tool


def test_every_kind_of_file_the_server_ships_rebuilds_it_when_it_changes() -> None:
    config = _Pyproject.model_validate(tomllib.loads((_REPO / "server" / "pyproject.toml").read_text()))
    keyed = {
        Path(key.file).suffix for key in config.tool.uv.cache_keys if key.file.startswith("../dlboard/**/*.")
    }
    shipped = {
        path.suffix
        for path in (_REPO / "dlboard").rglob("*")
        if path.is_file() and not _SKIPPED & set(path.relative_to(_REPO).parts)
    }

    assert shipped - keyed == set()
