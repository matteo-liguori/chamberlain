# pyright: basic
"""Soft findings of the design map: shown in the page's Checks panel, never failing a build.

Each finding is ``{"proposal", "kind", "text", "ref"}``; ``proposal`` is empty for findings
about the code itself. Sketch items (``detail = "sketch"``) are left alone by every check:
a sketch promises nothing yet.
"""


def suggest(name, candidates):
    """Close matches for a mistyped id or path, for error messages."""
    import difflib

    close = difflib.get_close_matches(name, list(candidates), n=3, cutoff=0.6)
    return f" Did you mean {', '.join(repr(c) for c in close)}?" if close else ""


HINTS = {
    "needs": "A step uses data nothing before it produces: add a step that gives it, fix the name, or leave it a sketch.",
    "tracks": "Two tracks change one module: agree an owner or a joint package so the work does not collide.",
    "evidence": "A detailed package should say what proves it is done; add 'evidence', or make it a sketch.",
    "commit": "Record the commit that finished it: set ID status=done commit=HEAD.",
    "owner": 'Say who decides: set ID decides="the owner" (or whoever it is).',
    "unanchored": "Name the modules this is about (a 'modules' list, or touches), so the map can tell when it goes stale.",
    "unmapped": "Add the module to a stage or group in architecture.toml, or to its ignore list.",
    "stale": "Code it describes changed after it was checked: re-read it, then run confirm ID.",
    "unconfirmed": "Never checked against the code: after re-reading, run confirm --all (or confirm ID).",
    "undocumented": "Add a module docstring saying what it does in plain words.",
    "untyped": "Add type hints on every parameter and the return.",
    "imports": "Import the module that defines the name, explicitly.",
    "patching": "Pass the value in instead of patching a project module.",
    "order": "A package that depends on unfinished work has started: check the dependency, or its status.",
    "orphan": "A step with no arrow in a flow: connect it in [flow], or remove it.",
    "noreport": "A finished package needs its end-of-work report: report NAME:ID FILE (report NAME:ID --template prints the three layers).",
    "layers": "A report has three '## ' sections, each with text; fix the file, or write it again with report NAME:ID FILE.",
    "oldreport": "The report says finished but the status says otherwise: set the status, or remove the report (report NAME:ID --remove).",
    "unattached": "A file of the plan folder belongs to no node: move it to docs/ID/ (attach NAME:ID FILE), or give a rules file its 'Applies to:' line.",
    "dangling": "A link names something that does not exist (a file, a node, a record card): fix the link, or put the missing piece in.",
    "gitcommit": "The recorded commit is not in this repository: fix the hash (set ID commit=HEAD).",
}


def _finding(out, proposal, kind, text, ref):
    out.append({"proposal": proposal, "kind": kind, "text": text, "ref": ref})


def _given_before(step, flow_edges, steps, stages):
    """Data names given by the steps upstream of ``step`` and by the stages before its stage."""
    preds = {}
    for a, b in flow_edges:
        preds.setdefault(b, set()).add(a)
    by_id = {s["id"]: s for s in steps}
    ancestors, todo = set(), [step["id"]]
    while todo:
        for p in preds.get(todo.pop(), ()):
            if p not in ancestors:
                ancestors.add(p)
                todo.append(p)
    given = {g for a in ancestors for g in by_id[a]["gives"]}
    order = {s["id"]: i for i, s in enumerate(stages)}
    here = order.get(step["stage"], len(stages))
    given |= {g for s in stages if order[s["id"]] < here for g in s["gives"]}
    return given


def proposal_findings(prop, stages):
    out = []
    pid = prop["id"]
    for flow_name in ("today", "proposal"):
        for step in prop["steps"]:
            if step["detail"] == "sketch" or step["in"] not in ("both", flow_name):
                continue
            given = _given_before(step, prop["flow"][flow_name], prop["steps"], stages)
            for need in step["needs"]:
                if need not in given:
                    _finding(
                        out,
                        pid,
                        "needs",
                        f"Step '{step['title']}' ({flow_name} flow) needs '{need}', "
                        "which no earlier step or stage gives.",
                        step["id"],
                    )
    track = {p["id"]: p["track"] for p in prop["packages"]}
    joint = {t["id"] for t in prop["tracks"] if t["joint"]}
    for touch in prop["touches"]:
        if touch["change"] == "reads" or not touch["target"].startswith(("module:", pid + ":")):
            continue
        tracks = {track[k] for k in touch["packages"]} - joint
        if len(tracks) > 1:
            where = touch["target"].split(":", 1)[1]
            names = ", ".join(k.split(":")[1] for k in touch["packages"])
            _finding(
                out,
                pid,
                "tracks",
                f"{where} is changed from tracks {' and '.join(sorted(tracks))} "
                f"(packages {names}).",
                touch["target"],
            )
    for p in prop["packages"]:
        if p["detail"] == "detailed" and not p["evidence"].strip():
            _finding(
                out,
                pid,
                "evidence",
                f"Package {p['local']} is detailed but names no evidence.",
                p["id"],
            )
        if p["status"] == "done" and not p["commit"]:
            _finding(
                out, pid, "commit", f"Package {p['local']} is done but records no commit.", p["id"]
            )
    status = {p["id"]: p["status"] for p in prop["packages"]}
    for p in prop["packages"]:
        late = [d for d in p["depends"] if status[d] != "done"]
        if p["status"] in ("done", "in progress") and late:
            names = ", ".join(d.split(":")[1] for d in late)
            _finding(
                out,
                pid,
                "order",
                f"Package {p['local']} is {p['status']} but depends on unfinished {names}.",
                p["id"],
            )
    for flow_name in ("today", "proposal"):
        used = {x for pair in prop["flow"][flow_name] for x in pair}
        for step in prop["steps"]:
            if (
                step["in"] in ("both", flow_name)
                and step["id"] not in used
                and len(prop["steps"]) > 1
            ):
                _finding(
                    out,
                    pid,
                    "orphan",
                    f"Step '{step['title']}' has no arrow in the {flow_name} flow.",
                    step["id"],
                )
    for d in prop["decisions"]:
        if d["status"] == "open" and not d["decides"]:
            _finding(
                out,
                pid,
                "owner",
                f"Decision '{d['title']}' is open and names nobody who decides it.",
                d["id"],
            )
    return out


def unmapped_findings(modules, stages, supports, ignore):
    """Code that belongs to no stage and no group, outside the ignored folders."""
    placed = {m for item in [*stages, *supports] for m in item["modules"]}
    out = []
    for module in modules:
        path = module["path"]
        if module["planned"] or module["id"] in placed:
            continue
        if any(path.startswith(i) or path.endswith(i) for i in ignore):
            continue
        _finding(
            out,
            "",
            "unmapped",
            f"{path} is in no stage and no group of architecture.toml.",
            module["id"],
        )
    return out


def anchors(data):
    """For every hand-written explanation: ``{box id: (entry, paths, named)}``.

    ``paths`` are the files of the code it is about, and ``named`` says whether it names any
    module at all (also a planned one). A stage or group is about its modules; a step about
    its modules; a package about the modules its proposal touches for it; a decision about its
    own modules and those of what it blocks. A module that exists only in a plan is not code
    yet: it counts as named, but has no file to compare against."""
    path = {m["id"]: m["path"] for m in data["modules"] if not m["planned"]}

    def split(ids):
        return {path[i] for i in ids if i in path}, bool(ids)

    found = {}
    for item in data["stages"] + data["supports"]:
        found[item["id"]] = (item, *split(set(item["modules"])))
    for prop in data["proposals"]:
        by_package, by_step = {}, {s["id"]: set(s["modules"]) for s in prop["steps"]}
        for touch in prop["touches"]:
            if not touch["target"].startswith("stage:"):
                for package in touch["packages"]:
                    by_package.setdefault(package, set()).add(touch["target"])
        for package in prop["packages"]:
            found[package["id"]] = (package, *split(by_package.get(package["id"], set())))
        for step in prop["steps"]:
            found[step["id"]] = (step, *split(by_step[step["id"]]))
        for decision in prop["decisions"]:
            blocked = by_package.get(decision["before"], set()) | by_step.get(
                decision["before"], set()
            )
            found[decision["id"]] = (decision, *split(set(decision["modules"]) | blocked))
    return {box: (entry, sorted(paths), named) for box, (entry, paths, named) in found.items()}


def unanchored_findings(data):
    """Explanations that name no module they are about (sketches promise nothing yet)."""
    out = []
    for box, (entry, _paths, named) in anchors(data).items():
        if named or entry.get("detail") == "sketch":
            continue
        proposal = "" if box.startswith(("stage:", "support:")) else box.split(":")[0]
        _finding(
            out,
            proposal,
            "unanchored",
            f"'{entry['title']}' is explained in words but names no module it is about, "
            "so the map cannot tell when it goes out of date.",
            box,
        )
    return out


RULES = (
    ("d", "undocumented", "modules with no docstring"),
    ("t", "untyped", "public functions without full type hints"),
    ("i", "imports", "import-style slips (star, dynamic, or through a package __init__)"),
    ("m", "patching", "places that patch a project module"),
)


def rule_findings(data):
    """Per stage and group, how much of its code falls short of the code-shape rules."""
    by_id = {m["id"]: m for m in data["modules"]}
    out = []
    for item in data["stages"] + data["supports"]:
        mods = [by_id[m] for m in item["modules"] if not by_id[m]["planned"]]
        for key, kind, text in RULES:
            n = sum(m["rules"].get(key, 0) for m in mods)
            if n:
                _finding(out, "", kind, f"{item['title']}: {n} {text}.", item["id"])
    return out
