"""Repository rules: imports at module top, a docstring on every module, one statement per line,
and a ratchet that keeps roles, connectors, the send rule and SQL each in one home, connectors
below the features, and import cycles from growing."""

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

MAIL_TYPE = "MailSend type test outside writes/ and connectors/ (the send rule reads REACH)"
CONNECTOR = "connector import outside connectors/, connections/ and wiring/"
ROLE = "role prefix written out outside schema/ (read ROLES and role_of)"
LAYER = "connector importing above its layer (connectors, domain, schema, ports and helpers)"
SQL = "SQL outside a repo module (keep it in the owning package's repo.py)"
LAUNCH = "process started without procflags.NO_WINDOW (a console flashes under the tick)"
ALLOWED: dict[str, dict[str, int]] = {
    MAIL_TYPE: {
        "domain/intents.py": 1,
        "safety/policy.py": 1,
        "schema/tools.py": 1,
        "surface/viewer/owner_api.py": 4,
    },
    CONNECTOR: {
        "surface/agent/app_server.py": 1,
        "surface/commands/thunderbird.py": 1,
        "surface/viewer/server.py": 1,
        "surface/viewer/signin_api.py": 2,
    },
    ROLE: {
        "connectors/caldav/setup.py": 1,
        "surface/commands/cleanup.py": 1,
    },
    LAYER: {},
    SQL: {
        "attention/collect.py": 6,
        "attention/suggest.py": 2,
        "attention/triage.py": 1,
        "attention/vanished.py": 2,
        "connections/owl_freshness.py": 5,
        "memory/artifacts.py": 1,
        "memory/checks.py": 2,
        "memory/history.py": 3,
        "memory/index.py": 1,
        "memory/metrics.py": 3,
        "memory/rotation.py": 4,
        "memory/sweeper.py": 1,
        "safety/approvals.py": 2,
        "writes/handlers.py": 3,
        "writes/held.py": 1,
        "writes/tool_calls.py": 3,
    },
    LAUNCH: {  # interactive commands, a windowed app, non-Windows branches, agent children
        "connections/agent_setup.py": 1,
        "connectors/thunderbird/setup.py": 1,
        "connectors/thunderbird/update.py": 3,
        "surface/agent/codex.py": 1,
        "surface/mcp_server.py": 2,
        "surface/schedule_install.py": 1,
        "surface/viewer/presence.py": 1,
    },
}
ROLE_PREFIX = re.compile(rf"({'|'.join(ROLES)}):")
BELOW_CONNECTORS = frozenset(
    {"connectors", "domain", "schema", "ports", "dataroot", "limits", "procflags"}
)
SQL_TEXT = re.compile(
    r"\s*(SELECT\b.*\bFROM|INSERT (OR \w+ )?INTO|UPDATE \w+ SET|DELETE FROM|REPLACE INTO)\b", re.S
)
LAUNCHERS = frozenset({"run", "Popen", "check_output", "call"})
CYCLES = [2, 2, 7]
"""Sizes of the groups of top-level packages that import each other: domain and schema; wiring
and surface (the commands open the app it assembles; it takes the pass adapter, transcripts
and viewer keeper from surface/agent and surface/viewer); and attention, memory, review, runs,
safety, writes and app, which lean on each other's stores. A new or larger group fails."""


def _kind(node: ast.AST, package: str, rel: str) -> str | None:
    """Which counted kind `node` is, if any."""
    if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("chamberlain."):
        target = (node.module or "").split(".")[1]
        if target == "connectors" and package not in ("connectors", "connections", "wiring"):
            return CONNECTOR
        if package == "connectors" and target not in BELOW_CONNECTORS:
            return LAYER
    if isinstance(node, ast.Call):
        func = node.func
        if getattr(func, "id", "") == "isinstance" and "MailSend" in ast.unparse(node.args[1]):
            return MAIL_TYPE if package not in ("writes", "connectors") else None
        if (
            isinstance(func, ast.Attribute)
            and getattr(func.value, "id", "") == "subprocess"
            and func.attr in LAUNCHERS
            and not any(k.arg == "creationflags" for k in node.keywords)
        ):
            return LAUNCH
    if isinstance(node, ast.MatchClass) and ast.unparse(node.cls) == "MailSend":
        return MAIL_TYPE if package not in ("writes", "connectors") else None
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and package != "schema"
        and ROLE_PREFIX.match(node.value)
    ):
        return ROLE
    if isinstance(node, ast.JoinedStr | ast.Constant) and package != "store":
        text = "".join(
            str(part.value) if isinstance(part, ast.Constant) else "x"
            for part in (node.values if isinstance(node, ast.JoinedStr) else [node])
        )
        if SQL_TEXT.match(text) and not rel.endswith(("/repo.py", "_repo.py")):
            return SQL
    return None


def _one_home() -> tuple[dict[str, Counter[str]], dict[str, set[str]]]:
    found: dict[str, Counter[str]] = {kind: Counter[str]() for kind in ALLOWED}
    imports: dict[str, set[str]] = {}
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        package = rel.split("/")[0].removesuffix(".py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("chamberlain."):
                target = (node.module or "").split(".")[1]
                if target != package:
                    imports.setdefault(package, set()).add(target)
            kind = _kind(node, package, rel)
            if kind is not None:
                found[kind][rel] += 1
    return found, imports


MODULE_CYCLES = [["writes.core", "writes.held", "writes.outside", "writes.resend"]]
"""Groups of modules that import each other. The one allowed is the write engine split over
four files that take the engine as an argument."""


def _module_cycles() -> list[list[str]]:
    paths = {
        path.relative_to(SRC)
        .with_suffix("")
        .as_posix()
        .replace("/", ".")
        .removesuffix(".__init__"): path
        for path in SRC.rglob("*.py")
    }
    edges: dict[str, set[str]] = {}
    for name, path in paths.items():
        out = edges.setdefault(name, set())
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("chamberlain."):
                base = (node.module or "").removeprefix("chamberlain.")
                out |= {
                    f"{base}.{a.name}" if f"{base}.{a.name}" in paths else base for a in node.names
                }
    reach: dict[str, set[str]] = {}
    for start in edges:
        seen: set[str] = set()
        todo = [start]
        while todo:
            for nxt in edges.get(todo.pop(), ()):
                if nxt not in seen:
                    seen.add(nxt)
                    todo.append(nxt)
        reach[start] = seen
    groups = {
        frozenset({n, *(m for m in reach[n] if n in reach[m])}) for n in edges if n in reach[n]
    }
    return sorted(sorted(group) for group in groups)


def _cycle_sizes(imports: dict[str, set[str]]) -> list[int]:
    reach = {p: set(t) for p, t in imports.items()}
    for _ in range(len(reach)):
        for targets in reach.values():
            targets |= {far for near in list(targets) for far in reach.get(near, ())}
    groups = {frozenset({p, *(t for t in reach[p] if p in reach.get(t, ()))}) for p in reach}
    return sorted(len(g) for g in groups if len(g) > 1)


def test_every_rule_and_store_stays_in_its_one_home() -> None:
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
    assert _module_cycles() == MODULE_CYCLES
