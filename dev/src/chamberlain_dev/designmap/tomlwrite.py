# pyright: basic
"""Write a proposal in one canonical layout, so two editors never produce diff noise.

The plan editor (``edits.py``) owns proposal files: it reads one with ``tomllib``, changes the
data, and writes it back with this module. Comments are not kept; every entry's keys come in a
fixed order, one key per line, every list on one line (options and flow arrows one per line).
"""

import json

HEADER_KEYS = ("title", "summary", "record", "archived")
ORDER = {
    "track": ("id", "title", "plain", "joint"),
    "package": (
        "id",
        "title",
        "detail",
        "status",
        "track",
        "depends",
        "work",
        "intent",
        "evidence",
        "risks",
        "commit",
        "checked",
        "record",
    ),
    "step": (
        "id",
        "title",
        "detail",
        "stage",
        "in",
        "kind",
        "plain",
        "intent",
        "today",
        "after",
        "packages",
        "modules",
        "needs",
        "gives",
        "checked",
        "record",
    ),
    "decision": (
        "id",
        "title",
        "question",
        "decides",
        "before",
        "status",
        "chosen",
        "reason",
        "modules",
        "options",
        "checked",
        "record",
    ),
    "touch": (
        "target",
        "id",
        "title",
        "change",
        "new",
        "stage",
        "branch",
        "note",
        "today",
        "after",
        "packages",
    ),
}
SECTIONS = ("track", "package", "step", "decision", "touch")  # the order of the file


def text(value):
    """TOML text of one value: a string, a bool, an int or a list of strings."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(text(v) for v in value) + "]"
    if isinstance(value, int):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def _keys(kind, entry):
    known = [k for k in ORDER[kind] if k in entry]
    return known + sorted(k for k in entry if k not in ORDER[kind])


def entry_lines(kind, entry):
    """The lines of one ``[[kind]]`` entry."""
    lines = [f"[[{kind}]]"]
    for key in _keys(kind, entry):
        value = entry[key]
        if key == "options":
            lines.append("options = [")
            for option in value:
                body = ", ".join(f"{k} = {text(option[k])}" for k in _option_keys(option))
                lines.append(f"  {{ {body} }},")
            lines.append("]")
        else:
            lines.append(f"{key} = {text(value)}")
    return lines


def _option_keys(option):
    return [k for k in ("label", "effect") if k in option] + sorted(
        k for k in option if k not in ("label", "effect")
    )


def document(raw):
    """The whole proposal as canonical TOML text."""
    blocks = []
    head = [f"{k} = {text(raw[k])}" for k in HEADER_KEYS if k in raw]
    blocks.append("\n".join(head))
    for kind in SECTIONS:
        for entry in raw.get(kind, []):
            blocks.append("\n".join(entry_lines(kind, entry)))
        if kind == "step" and any(raw.get("flow", {}).values()):
            blocks.append(_flow_lines(raw["flow"]))
    return "\n\n".join(blocks) + "\n"


def _flow_lines(flow):
    lines = ["[flow]"]
    for mode in ("today", "proposal"):
        pairs = flow.get(mode, [])
        if pairs:
            lines.append(f"{mode} = [")
            lines.extend(f"  {text(list(pair))}," for pair in pairs)
            lines.append("]")
        else:
            lines.append(f"{mode} = []")
    return "\n".join(lines)
