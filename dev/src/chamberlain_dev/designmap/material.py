# pyright: basic
"""The written material of a plan folder: end-of-work reports, attachments and rules.

A plan is one folder, ``proposals/NAME/``, that owns every piece of it once::

    plan.toml            the spine (packages, steps, decisions, touches); written only by the editor
    reports/ID.md        the end-of-work report of package, step or decision ID, in three layers
    docs/ID/*.md         derivations, specs, results and hand-overs that belong to node ID
    rules/*.md           rules and procedure that are not about one node; the line
                         ``Applies to: p3, stage:solve`` (or ``all``) says which nodes and stages

The text files are plain Markdown, edited in place; the editor (``report``, ``attach``) puts them
where they belong and refuses malformed ones. The page shows a report on its node (plain words
first, the technical layer folded), the attachments under it, and the rules in their own part.
Every finding here is soft: it is listed by ``--check`` and in the page's Checks panel.
"""

import re
from pathlib import Path

REPORT_LAYERS = (
    ("plain", "In plain words", "what it does, in the context of the rest of the harness"),
    (
        "results",
        "Headline results",
        "the numbers that matter, each with the commit or file it comes from",
    ),
    (
        "technical",
        "Technical detail",
        "the derivation, the method, what was tried and what is left",
    ),
)
APPLIES = re.compile(r"^\s*Applies to:\s*(.+?)\s*$", re.IGNORECASE)
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
MARKDOWN_LINK = re.compile(r"\]\(([^)\s#]+\.md)(?:#[^)\s]*)?\)")
DOC_PATH = re.compile(r"(?<![\w/.-])(docs/[\w./-]*\w\.md)\b")


class MaterialError(ValueError):
    """A report or attachment cannot be accepted; the message says what is wrong."""


def report_template() -> str:
    """The three-layer report skeleton an agent fills in."""
    parts = ["# <package or step title>: end-of-work report", ""]
    for _key, heading, what in REPORT_LAYERS:
        parts += [f"## {heading}", f"<{what}>", ""]
    return "\n".join(parts)


def split_layers(text: str) -> dict:
    """The three layers of a report as ``{key: text}``; a layer that is absent or empty is ``""``."""
    wanted = {heading: key for key, heading, _ in REPORT_LAYERS}
    layers = {key: [] for key in wanted.values()}
    current = None
    in_code = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
        match = None if in_code else HEADING.match(line)
        if match and len(match.group(1)) == 2:
            current = wanted.get(match.group(2))
            continue
        if current:
            layers[current].append(line)
    return {key: "\n".join(lines).strip() for key, lines in layers.items()}


def check_report(text: str) -> dict:
    """The layers of a report; raises ``MaterialError`` naming every missing or empty one."""
    layers = split_layers(text)
    missing = [heading for key, heading, _ in REPORT_LAYERS if not layers[key]]
    if missing:
        raise MaterialError(
            "a report has three '## ' sections, each with text: "
            + ", ".join(f"'{heading}'" for _k, heading, _w in REPORT_LAYERS)
            + f"; missing or empty: {', '.join(repr(m) for m in missing)}"
        )
    return layers


def title_of(text: str, fallback: str) -> str:
    """The first ``# `` heading of a Markdown text (``fallback`` when there is none)."""
    for line in text.splitlines():
        match = HEADING.match(line)
        if match and len(match.group(1)) == 1:
            return match.group(2)
    return fallback


def applies_to(text: str) -> list:
    """The targets named by the ``Applies to:`` line near the top of a rules file."""
    for line in text.splitlines()[:12]:
        match = APPLIES.match(line)
        if match:
            return [x.strip() for x in match.group(1).replace("`", "").split(",") if x.strip()]
    return []


def with_applies(text: str, targets: list) -> str:
    """``text`` with its ``Applies to:`` line set to ``targets`` (added under the first heading)."""
    line = "Applies to: " + ", ".join(targets)
    lines = text.splitlines()
    for i, old in enumerate(lines[:12]):
        if APPLIES.match(old):
            lines[i] = line
            return "\n".join(lines) + "\n"
    at = next((i + 1 for i, old in enumerate(lines[:3]) if HEADING.match(old)), 0)
    return "\n".join([*lines[:at], "", line, "", *lines[at:]]) + "\n"


def read(path: Path) -> str:
    """The text of a file, as UTF-8."""
    return path.read_text(encoding="utf-8")


def attachment_path(folder: Path, node: str, name: str, rule: bool) -> Path:
    """Where an attachment of ``node`` (or a rules file) lives in the plan folder."""
    return folder / "rules" / name if rule else folder / "docs" / node / name


def _stage_sets(prop: dict, stage_of_module: dict) -> dict:
    """For every node id of the proposal, the set of stage ids its work is about."""
    out = {}
    for step in prop["steps"]:
        stages = {step["stage"]} if step["stage"] else set()
        stages |= {stage_of_module[m] for m in step["modules"] if m in stage_of_module}
        out[step["id"]] = stages
    for package in prop["packages"]:
        stages = set()
        for step in prop["steps"]:
            if package["id"] in step["packages"]:
                stages |= out[step["id"]]
        for touch in prop["touches"]:
            if package["id"] in touch["packages"]:
                target = touch["target"]
                stages |= (
                    {target}
                    if target.startswith("stage:")
                    else ({stage_of_module[target]} if target in stage_of_module else set())
                )
        out[package["id"]] = stages
    for decision in prop["decisions"]:
        out[decision["id"]] = set(out.get(decision["before"], ()))
    return out


def _finding(out: list, proposal: str, kind: str, text: str, ref: str) -> None:
    out.append({"proposal": proposal, "kind": kind, "text": text, "ref": ref})


def _mentions(
    text: str, name: str, nodes: set, where: str, base: Path, root: Path, out: list, ref: str
):
    """Findings for links in a plan text that lead nowhere: relative Markdown links (from the
    file's folder or the repository root), ``docs/*.md`` paths and ``NAME:ID`` mentions."""
    for target in MARKDOWN_LINK.findall(text):
        if re.match(r"^(https?:|mailto:|#)", target):
            continue
        if not (root / target).exists() and not (base / target).exists():
            _finding(out, name, "dangling", f"{where}: the link '{target}' leads nowhere.", ref)
    for path in sorted(set(DOC_PATH.findall(text))):
        if not (root / path).exists():
            _finding(out, name, "dangling", f"{where}: the file '{path}' does not exist.", ref)
    for local in sorted(set(re.findall(rf"\b{re.escape(name)}:([a-z][a-z0-9]*)\b", text))):
        if local not in nodes:
            _finding(
                out, name, "dangling", f"{where}: '{name}:{local}' is not a node of the plan.", ref
            )


def load(folder: Path, prop: dict, stage_of_module: dict, root: Path) -> tuple:
    """Read the folder's reports, attachments and rules into ``prop`` (and its nodes).

    Adds to every package, step and decision ``report`` (bool), ``docs`` (``[[key, title]]``)
    and ``rules`` (keys of the rules that apply); to the proposal ``rules`` (``[{key, title,
    applies}]``). Returns ``(texts, findings)``: ``texts`` maps a key to the text the page shows
    (``report:<box id>`` to the layers, ``file:<key>`` to a file, ``record:<path>`` to a
    branch card), ``findings`` the soft findings."""
    name = prop["id"]
    nodes = {x["local"]: x for kind in ("packages", "steps", "decisions") for x in prop[kind]}
    stages = _stage_sets(prop, stage_of_module)
    texts, findings = {}, []

    def key_of(path: Path) -> str:
        return f"{name}:{path.relative_to(folder).as_posix()}"

    def rel(path: Path) -> str:
        return f"{name}/{path.relative_to(folder).as_posix()}"

    for node in nodes.values():
        node.update({"report": False, "docs": [], "rules": []})
    for path in sorted((folder / "reports").glob("*.md")):
        local = path.stem
        text = read(path)
        if local not in nodes:
            _finding(
                findings,
                name,
                "unattached",
                f"{rel(path)} is the report of '{local}', which is not a node of the plan.",
                f"proposal:{name}",
            )
            continue
        node = nodes[local]
        try:
            texts[f"report:{node['id']}"] = check_report(text)
            node["report"] = True
        except MaterialError as error:
            _finding(findings, name, "layers", f"{rel(path)}: {error}.", node["id"])
        if node in prop["packages"] and node["status"] != "done":
            _finding(
                findings,
                name,
                "oldreport",
                f"'{node['title']}' has a report but its status is '{node['status']}': "
                "is it finished? Set the status, or remove the report.",
                node["id"],
            )
        _mentions(text, name, set(nodes), rel(path), path.parent, root, findings, node["id"])
    for path in sorted((folder / "docs").glob("*/*.md")):
        local = path.parent.name
        text = read(path)
        if local not in nodes:
            _finding(
                findings,
                name,
                "unattached",
                f"{rel(path)} is attached to '{local}', which is not a node of the plan "
                "(docs/ID/ names the node that owns the file).",
                f"proposal:{name}",
            )
            continue
        key = key_of(path)
        texts[f"file:{key}"] = text
        nodes[local]["docs"].append([key, title_of(text, path.stem)])
        _mentions(
            text, name, set(nodes), rel(path), path.parent, root, findings, nodes[local]["id"]
        )
    for path in sorted((folder / "docs").glob("*.md")):
        _finding(
            findings,
            name,
            "unattached",
            f"{rel(path)} sits in docs/ but belongs to no node: move it to docs/ID/.",
            f"proposal:{name}",
        )
    prop["rules"] = []
    stage_ids = set(stage_of_module.values())
    for path in sorted((folder / "rules").glob("*.md")):
        text = read(path)
        key, targets = key_of(path), applies_to(text)
        texts[f"file:{key}"] = text
        resolved = []
        if not targets:
            _finding(
                findings,
                name,
                "unattached",
                f"{rel(path)} has no 'Applies to:' line, so it is linked to nothing.",
                f"proposal:{name}",
            )
        for target in targets:
            if target == "all":
                resolved += [x["id"] for x in nodes.values()]
            elif target in nodes:
                resolved.append(nodes[target]["id"])
            elif target in stage_ids:
                resolved += [x["id"] for x in nodes.values() if target in stages[x["id"]]]
            else:
                _finding(
                    findings,
                    name,
                    "dangling",
                    f"{rel(path)} applies to '{target}', which is neither a node, a stage "
                    "nor 'all'.",
                    f"proposal:{name}",
                )
        prop["rules"].append(
            {
                "key": key,
                "title": title_of(text, path.stem),
                "applies": sorted(set(resolved)),
                "targets": targets,
            }
        )
        for node in nodes.values():
            if node["id"] in resolved:
                node["rules"].append(key)
        _mentions(
            text, name, set(nodes), rel(path), path.parent, root, findings, f"proposal:{name}"
        )
    for node in nodes.values():
        broken = any(f["ref"] == node["id"] and f["kind"] == "layers" for f in findings)
        due = node in prop["packages"] and node["status"] == "done" and not node["report"]
        if due and not broken:
            text = f"'{node['title']}' is done but has no end-of-work report."
            _finding(findings, name, "noreport", text, node["id"])
    for ref in [prop["record"]] + [x["record"] for x in nodes.values()]:
        if not ref:
            continue
        if (root / ref).is_file():
            texts[f"record:{ref}"] = read(root / ref)
        else:
            _finding(
                findings,
                name,
                "dangling",
                f"the record link '{ref}' leads nowhere.",
                f"proposal:{name}",
            )
    return texts, findings


def rules_for(prop: dict, node: dict) -> list:
    """The rules that apply to a node, as ``[{key, title}]``."""
    by_key = {r["key"]: r for r in prop["rules"]}
    return [by_key[k] for k in node["rules"]]


def describe(prop: dict, texts: dict, node: dict, full: bool = False) -> str:
    """What an agent reads about a node besides its entry: report, attachments, rules, record card."""
    out = []
    layers = texts.get(f"report:{node['id']}")
    if layers:
        out.append(f"--- report ({prop['id']}/reports/{node['local']}.md)")
        for key, heading, _what in REPORT_LAYERS:
            out += [f"## {heading}", layers[key], ""]
    else:
        out.append(
            "--- no report yet"
            + (" (it is done: `report` is due)" if node.get("status") == "done" else "")
        )
    for key, title in node["docs"]:
        path = key.split(":", 1)[1]
        out.append(f"--- attachment {prop['id']}/{path}: {title}")
        if full:
            out += [texts[f"file:{key}"], ""]
    if node["docs"] and not full:
        out.append(
            "    (show NAME:ID --full prints the attachments; show NAME:docs/ID/FILE one of them)"
        )
    for rule in rules_for(prop, node):
        path = rule["key"].split(":", 1)[1]
        out.append(f"--- rule {prop['id']}/{path}: {rule['title']}")
        if full:
            out += [texts[f"file:{rule['key']}"], ""]
    if node.get("record"):
        out.append(f"--- record card {node['record']}")
        if full and f"record:{node['record']}" in texts:
            out += [texts[f"record:{node['record']}"], ""]
    return "\n".join(out)
