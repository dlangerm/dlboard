"""
Refuse a tuple of more than four members at precommit time: a `typing.NamedTuple` says what each one is.

Two things are refused: a `tuple[...]` type that long, wherever it is written, and a tuple that long returned or yielded
as it is, which is how one hides behind a `tuple[Any, ...]` annotation.

Note: This script is pre-commit so we can't use any dependencies outside of the std lib.
"""

import argparse
import ast
import sys
import typing
from collections.abc import Iterator
from pathlib import Path

MAX_MEMBERS: typing.Final = 4


def _members(node: ast.AST) -> int:
    """How many members the tuple type or returned tuple that `node` is has; 0 if it is neither."""
    match node:
        case (
            ast.Subscript(value=ast.Name(id="tuple"), slice=ast.Tuple(elts=members))
            | ast.Return(value=ast.Tuple(elts=members))
            | ast.Yield(value=ast.Tuple(elts=members))
        ):
            return len(members)
        case _:
            return 0


def _check(file_path: Path) -> Iterator[str]:
    """Each tuple in `file_path` that is too long to be read by position."""
    for node in ast.walk(ast.parse(file_path.read_text(encoding="utf-8"), file_path)):
        if (members := _members(node)) > MAX_MEMBERS:
            yield (
                f"{file_path}:{typing.cast('ast.expr | ast.stmt', node).lineno}: A tuple of {members} members: "
                "make it a `NamedTuple`, whose fields say what each one is (a Dash callback can return one)."
            )


def _main() -> None:
    parser = argparse.ArgumentParser(description="Check for long unnamed tuples in the given Python files.")
    parser.add_argument("source_files", nargs="*", type=Path, help="Files to check.")
    if errors := [error for file_path in parser.parse_args().source_files for error in _check(file_path)]:
        sys.stderr.write("\n".join(errors) + "\n")
        sys.exit(1)


if __name__ == "__main__":
    _main()
