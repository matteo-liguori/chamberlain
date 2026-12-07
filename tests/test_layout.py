"""Repository rules: imports at module top, a docstring on every module, one statement per line."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "chamberlain"


def _imports(path: Path) -> list[tuple[str, int, bool]]:
    """`(module, line, at_top_level)` for every import in a file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    top_level = {id(node) for node in tree.body}
    found: list[tuple[str, int, bool]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((alias.name, node.lineno, id(node) in top_level) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append((node.module, node.lineno, id(node) in top_level))
    return found


def test_d13_imports_are_at_module_top() -> None:
    nested = [
        f"{path.relative_to(SRC)}:{line} imports {module}"
        for path in sorted(SRC.rglob("*.py"))
        for module, line, top in _imports(path)
        if not top and path.relative_to(SRC).as_posix() != "surface/commands/v1.py"  # D-13
    ]
    assert not nested


def test_every_module_has_a_docstring() -> None:
    missing = [
        str(path.relative_to(SRC))
        for path in sorted(SRC.rglob("*.py"))
        if ast.get_docstring(ast.parse(path.read_text(encoding="utf-8"))) is None
    ]
    assert not missing


def test_no_semicolon_joined_statements() -> None:
    joined: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for parent in ast.walk(tree):
            body = getattr(parent, "body", None)
            if not isinstance(body, list):
                continue
            lines = [node.lineno for node in body if isinstance(node, ast.stmt)]
            if len(lines) != len(set(lines)):
                joined.append(str(path.relative_to(SRC)))
    assert not joined
