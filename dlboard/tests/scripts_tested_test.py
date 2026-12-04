"""
Every browser-side script (`dlboard/**/*.js`) has a unit test: a test module beside it, or above it, names it.

A test module says which scripts it tests in its docstring, each in backticks, as the scripts' tests do; one in the `tests`
(or `_tests`) directory of the script's own directory, or of one it is in. A guard against a script nobody wrote a test
for: it checks that a test module names the script, not that its tests call it.
"""

import ast
import re
from pathlib import Path

_PACKAGE = Path(__file__).parents[1]
_NAMED = re.compile(r"`([\w.-]+\.js)`")


def _named_by(test: Path) -> set[str]:
    """The scripts test module `test` names in its docstring."""
    return set(_NAMED.findall(ast.get_docstring(ast.parse(test.read_text())) or ""))


def test_every_script_is_named_by_a_test_beside_or_above_it() -> None:
    named: dict[Path, set[str]] = {}  # by the directory whose tests name them
    for test in _PACKAGE.rglob("*_test.py"):
        named.setdefault(test.parent.parent, set()).update(_named_by(test))

    untested = [
        str(script.relative_to(_PACKAGE))
        for script in sorted(_PACKAGE.rglob("*.js"))
        if not any(
            script.name in scripts and script.is_relative_to(owner) for owner, scripts in named.items()
        )
    ]

    assert untested == []
