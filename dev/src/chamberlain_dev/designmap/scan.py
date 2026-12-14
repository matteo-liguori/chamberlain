# pyright: basic
"""Read the code structure of the repository with ``ast`` only (no project imports).

For every ``.py`` file under the scanned folders: path, first docstring sentence, line
count, top-level classes and functions (name, lines, first docstring sentence) and the
project modules it imports (anywhere in the file, including lazy imports).
"""

import ast
from pathlib import Path

SKIP_PARTS = {"__pycache__", "dist", ".venv", "node_modules"}


def first_sentence(doc, limit=200):
    """First sentence of the first paragraph of a docstring, whitespace collapsed.

    ``None`` when the code has no docstring (the page then says so; it never invents one)."""
    if not doc or not doc.strip():
        return None
    paragraph = " ".join(doc.strip().split("\n\n")[0].split())
    cut = paragraph.find(". ")
    text = paragraph if cut < 0 else paragraph[: cut + 1]
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "..."


def module_name(path, folder=""):
    """Dotted module name of a repo-relative path under the import root ``folder`` (``src``
    for ``src/chamberlain/x.py`` gives ``chamberlain.x``; ``__init__`` names its package)."""
    path = path[len(folder) + 1 :] if folder and path.startswith(folder + "/") else path
    parts = path[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _resolve(node, name, known, package):
    """Project modules named by one import statement (names in ``known``)."""
    found = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            parts = alias.name.split(".")
            for end in range(len(parts), 0, -1):
                if ".".join(parts[:end]) in known:
                    found.append(".".join(parts[:end]))
                    break
        return found
    base = node.module or ""
    if node.level:
        up = package.split(".")
        up = up[: len(up) - (node.level - 1)] if node.level > 1 else up
        base = ".".join(part for part in (".".join(up), base) if part)
    for alias in node.names:
        if f"{base}.{alias.name}" in known:
            found.append(f"{base}.{alias.name}")
        elif base in known:
            found.append(base)
    return found


def fully_typed(node):
    """True when every parameter and the return value of a function has an annotation."""
    args = node.args
    params = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    params += [p for p in (args.vararg, args.kwarg) if p is not None]
    return node.returns is not None and all(p.annotation is not None for p in params)


def style_counts(tree, known, name, package):
    """How often a file breaks the import and patching rules:
    ``star`` (``from x import *``), ``dynamic`` (importlib / ``__import__``) and ``monkey``
    (assigning to an attribute of an imported project module, or ``setattr`` on one)."""
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(
                (alias.asname or alias.name.split(".")[0])
                for alias in node.names
                if _resolve(ast.Import(names=[alias]), name, known, package)
            )
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                up = package.split(".")
                up = up[: len(up) - (node.level - 1)] if node.level > 1 else up
                base = ".".join(part for part in (".".join(up), base) if part)
            modules.update(
                (alias.asname or alias.name)
                for alias in node.names
                if f"{base}.{alias.name}" in known
            )
    count = {"star": 0, "dynamic": 0, "monkey": 0}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
            count["star"] += 1
        elif isinstance(node, ast.Call):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if called in ("import_module", "__import__"):
                count["dynamic"] += 1
            elif called == "setattr" and node.args and getattr(node.args[0], "id", None) in modules:
                count["monkey"] += 1
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            count["monkey"] += sum(
                1
                for target in targets
                if isinstance(target, ast.Attribute)
                and getattr(target.value, "id", None) in modules
            )
    return count


def scan(root, folders):
    """Return ``{repo-relative path: info}`` for every Python file under ``folders``."""
    root = Path(root)
    files = []
    folder_of = {}
    for folder in folders:
        base = root / folder
        if base.is_dir():
            for path in sorted(base.rglob("*.py")):
                if not SKIP_PARTS & set(path.relative_to(root).parts):
                    files.append(path.relative_to(root).as_posix())
                    folder_of[files[-1]] = folder
    known = {module_name(path, folder_of[path]): path for path in files}
    result = {}
    for path in files:
        source = (root / path).read_text(encoding="utf-8")
        try:
            tree = ast.parse(source, filename=path)
        except SyntaxError as error:
            raise ValueError(f"scan: cannot parse {path}: {error}") from error
        name = module_name(path, folder_of[path])
        package = name if path.endswith("/__init__.py") else name.rpartition(".")[0]
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                imports.update(known[m] for m in _resolve(node, name, known, package))
        # a module named in a string is started by name (python -m tools.x): count it as used
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and "." in node.value:
                target = known.get(node.value)
                if target and not target.endswith("__init__.py"):
                    imports.add(target)
        imports.discard(path)
        classes, functions = [], []
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                target = classes
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                target = functions
            else:
                continue
            entry = {
                "name": node.name,
                "lines": (node.end_lineno or node.lineno) - node.lineno + 1,
                "doc": first_sentence(ast.get_docstring(node), 90),
                "line": node.lineno,
            }
            if target is functions:
                entry["typed"] = fully_typed(node)
            target.append(entry)
        result[path] = {
            "path": path,
            "doc": first_sentence(ast.get_docstring(tree)),
            "lines": len(source.splitlines()),
            "classes": classes,
            "functions": functions,
            "imports": sorted(imports),
            "style": style_counts(tree, known, name, package),
        }
    return result
