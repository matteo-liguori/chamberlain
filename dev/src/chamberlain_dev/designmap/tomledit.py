# pyright: basic
"""Edit single entries of the design map's TOML files in place, keeping comments and layout.

Only one-line values are written or replaced (a multi-line value is refused: edit it by hand).
After every edit the caller reloads the model, so a bad value is caught and rolled back.
"""

import json
import re

TABLES = ("stage", "support", "step", "package", "decision")
HEADER = re.compile(r"^\[\[(\w+)\]\]\s*$")
ID_LINE = re.compile(r'^id\s*=\s*"([^"]+)"')


class TomlEditError(ValueError):
    """The entry or key cannot be edited by this tool."""


def value_text(value):
    """TOML text of a string or a list of strings."""
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(json.dumps(v, ensure_ascii=False) for v in value) + "]"
    return json.dumps(value, ensure_ascii=False)


def _multiline(rest):
    rest = rest.strip()
    if rest.startswith('"""'):
        return rest.count('"""') < 2
    if rest.startswith("["):
        return rest.count("[") != rest.count("]")
    return False


def edit(text, edits):
    """``text`` with ``edits = {(table, local id): {key: value}}`` applied.

    Returns the new text and the set of entries found. A key already present on one line is
    replaced; otherwise it is added after the entry's ``id`` line."""
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.startswith("[")]
    found = set()
    for n in range(len(starts)):
        start = starts[n]
        end = starts[n + 1] if n + 1 < len(starts) else len(lines)
        header = HEADER.match(lines[start])
        if not header or header.group(1) not in TABLES:
            continue
        ids = [(i, ID_LINE.match(lines[i])) for i in range(start + 1, end)]
        ids = [(i, m) for i, m in ids if m]
        if not ids or (header.group(1), ids[0][1].group(1)) not in edits:
            continue
        key = (header.group(1), ids[0][1].group(1))
        at = ids[0][0]
        eol = "\r\n" if lines[at].endswith("\r\n") else "\n"
        if not lines[at].endswith("\n"):
            lines[at] += eol
        for name, value in edits[key].items():
            new = f"{name} = {value_text(value)}{eol}"
            existing = [
                i for i in range(start + 1, end) if re.match(rf"^{re.escape(name)}\s*=", lines[i])
            ]
            if existing:
                if _multiline(lines[existing[0]].split("=", 1)[1]):
                    raise TomlEditError(
                        f"'{name}' of {key[0]} '{key[1]}' spans several lines: edit it by hand"
                    )
                lines[existing[0]] = new
            else:
                lines.insert(at + 1, new)
                end += 1
                for later in range(n + 1, len(starts)):
                    starts[later] += 1
        found.add(key)
    return "".join(lines), found
