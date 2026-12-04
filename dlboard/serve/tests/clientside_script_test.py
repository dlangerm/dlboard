from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from dlboard.serve import ClientsideScript

if TYPE_CHECKING:
    from pathlib import Path

    from dlboard.conftest import ScriptPage


def test_clientside_script_asserts_the_path_exists(tmp_path: Path) -> None:
    with pytest.raises(AssertionError):
        ClientsideScript(tmp_path / "missing.js")


def test_clientside_script_reads_the_file_contents(tmp_path: Path) -> None:
    path = tmp_path / "script.js"
    path.write_text("function foo(n) { return n; }")

    assert ClientsideScript(path).source == "function foo(n) { return n; }"


@pytest.mark.browser
def test_a_bound_script_is_called_with_its_values_first(tmp_path: Path, script_page: ScriptPage) -> None:
    path = tmp_path / "script.js"
    path.write_text("// says who\nfunction foo(names, n) { return `${names.a}:${n}`; }\n")

    assert script_page.call(ClientsideScript(path).bind({"a": "x&y"}), 3) == "x&y:3"
