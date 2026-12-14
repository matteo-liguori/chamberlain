"""Repository rules: imports at module top, a docstring on every module, one statement per line,
and a ratchet that keeps roles, connectors and the send rule in one home."""

import ast
import re
from collections import Counter
from pathlib import Path

from chamberlain.schema.base import ROLES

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


# --- one home: these counts may only go down --------------------------------------------

ALLOWED: dict[str, dict[str, int]] = {
    "MailSend type test outside writes/ and connectors/ (the send rule reads REACH)": {
        "domain/intents.py": 1,
        "safety/policy.py": 1,
        "schema/tools.py": 1,
        "surface/viewer/owner_api.py": 4,
    },
    "connector import outside connectors/ and connections/": {
        "surface/agent/app_server.py": 1,
        "surface/commands/thunderbird.py": 1,
        "surface/viewer/server.py": 1,
        "surface/viewer/signin_api.py": 2,
    },
    "role prefix written out outside schema/ (read ROLES and role_of)": {
        "connectors/caldav/setup.py": 1,
        "surface/commands/cleanup.py": 1,
    },
}
ROLE_PREFIX = re.compile(rf"({'|'.join(ROLES)}):")
CYCLES = [2, 12]
"""Sizes of the groups of top-level packages that import each other: domain and schema, and
twelve feature packages. Untangling them is its own work; a new or larger group fails."""


def _one_home() -> tuple[dict[str, Counter[str]], dict[str, set[str]]]:
    kinds = list(ALLOWED)
    found: dict[str, Counter[str]] = {kind: Counter[str]() for kind in kinds}
    imports: dict[str, set[str]] = {}
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        package = rel.split("/")[0].removesuffix(".py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("chamberlain."):
                target = (node.module or "").split(".")[1]
                if target != package:
                    imports.setdefault(package, set()).add(target)
                if target == "connectors" and package not in ("connectors", "connections"):
                    found[kinds[1]][rel] += 1
            mail_type = (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", "") == "isinstance"
                and "MailSend" in ast.unparse(node.args[1])
            ) or (isinstance(node, ast.MatchClass) and ast.unparse(node.cls) == "MailSend")
            if mail_type and package not in ("writes", "connectors"):
                found[kinds[0]][rel] += 1
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and package != "schema"
                and ROLE_PREFIX.match(node.value)
            ):
                found[kinds[2]][rel] += 1
    return found, imports


def _cycle_sizes(imports: dict[str, set[str]]) -> list[int]:
    reach = {p: set(t) for p, t in imports.items()}
    for _ in range(len(reach)):
        for targets in reach.values():
            targets |= {far for near in list(targets) for far in reach.get(near, ())}
    groups = {frozenset({p, *(t for t in reach[p] if p in reach.get(t, ()))}) for p in reach}
    return sorted(len(g) for g in groups if len(g) > 1)


def test_roles_connectors_and_the_send_rule_stay_in_one_home() -> None:
    found, imports = _one_home()
    changed = {
        kind: {f: n for f, n in sorted(found[kind].items()) if n != ALLOWED[kind].get(f, 0)}
        | {f: 0 for f in ALLOWED[kind] if f not in found[kind]}
        for kind in ALLOWED
    }
    assert not any(changed.values()), (
        "One home moved. A count that rose: move the code home. A count that fell: lower "
        f"ALLOWED to match. {changed}"
    )
    assert _cycle_sizes(imports) == CYCLES
