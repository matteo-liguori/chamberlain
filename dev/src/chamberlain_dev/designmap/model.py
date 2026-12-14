# pyright: basic
"""Load the hand-written architecture and proposals, merge the scanned code, validate.

Every box has a stable id (``stage:solve``, ``module:src/chamberlain/safety/policy.py``,
``whatsapp:s1``) and a hash route derived from it (letters, digits, hyphens).
The result is a plain dict that ``build`` serialises as the page's data block.
Errors (``ModelError``) stop the build; soft findings come from ``checks``.
"""

import re
import tomllib
from pathlib import Path

from chamberlain_dev.designmap import checks, freshness, material
from chamberlain_dev.designmap import scan as scanner

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
MAP = ROOT / "docs" / "designmap"
"""The hand-written part: ``architecture.toml`` and the plan folders under ``proposals/``."""
ARCHITECTURE = MAP / "architecture.toml"
PROPOSALS = MAP / "proposals"
STATUSES = ("done", "in progress", "planned")
STEP_IN = ("both", "today", "proposal")
STEP_KIND = ("same", "changed", "new", "replaced")
DETAILS = ("sketch", "detailed")
CHANGES = ("added", "changed", "removed", "reads")
VIEWS = ("code", "algorithm", "roadmap")
FORBIDDEN = {"settings", "sidebar", "customize", "upgrade", "downloads"}
LOCAL_ID = re.compile(r"^[a-z][a-z0-9]*$")
PROPOSAL_ID = re.compile(r"^[a-z][a-z0-9_]*$")


class ModelError(ValueError):
    """An entry of the hand-written model is wrong; the message names it."""


def route_of(box_id):
    """Hash route of a box id: lower case, every run of other characters becomes one hyphen."""
    return re.sub(r"[^a-z0-9]+", "-", box_id.lower()).strip("-")


def _need(entry, key, where, kind: type = str):
    value = entry.get(key)
    if not isinstance(value, kind) or (kind is str and not value.strip()):
        raise ModelError(f"{where}: missing or invalid '{key}'")
    return value


def _unique(seen, key, where):
    if key in seen:
        raise ModelError(f"{where}: duplicate id '{key}'")
    seen.add(key)


def _read(path):
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ModelError(f"{path.name}: cannot read: {error}") from error


def plan_file(plans, name):
    """The spine of plan ``name``: ``plans/NAME/plan.toml`` (the folder owns everything else)."""
    return Path(plans) / name / "plan.toml"


def plan_names(plans):
    """The names of the plan folders in ``plans``; an old-layout ``NAME.toml`` is an error."""
    plans = Path(plans)
    old = sorted(p.name for p in plans.glob("*.toml"))
    if old:
        raise ModelError(
            f"{plans.name}/{old[0]}: plans are folders now: move it to "
            f"{plans.name}/{old[0][:-5]}/plan.toml (and keep every other file of the plan there)"
        )
    return sorted(p.parent.name for p in plans.glob("*/plan.toml"))


def rule_counts(info):
    """The ways a module falls short of the code-shape rules, as short keys (zeros left out):
    ``d`` no module docstring (the repository's rule; functions need none), ``t`` public
    functions without full type hints,
    ``i`` import-style slips (star or dynamic imports, imports through a package ``__init__``),
    ``m`` monkeypatching."""

    def public(entries):
        return [e for e in entries if not e["name"].startswith("_")]

    counts = {
        "d": int(info["doc"] is None),
        "t": sum(not e["typed"] for e in public(info["functions"])),
        "i": info["style"]["star"]
        + info["style"]["dynamic"]
        + sum(p.endswith("__init__.py") for p in info["imports"]),
        "m": info["style"]["monkey"],
    }
    return {key: n for key, n in counts.items() if n}


class _Modules:
    """Scanned modules plus the modules a proposal plans, addressed by path or local id."""

    def __init__(self, scanned):
        self.items = []
        self.by_path = {}
        self.archive = None  # the archived proposal being read: its missing paths are not refused
        for path, info in scanned.items():
            self._add(f"module:{path}", path, info, planned=False)
        order = {path: i for i, path in enumerate(self.by_path)}
        for item in self.items:
            info = scanned[item["path"]]
            item["imports"] = [order[p] for p in info["imports"]]
            item["rules"] = rule_counts(info)

    def _add(self, box_id, path, info, planned, **extra):
        item = {
            "id": box_id,
            "path": path,
            "doc": info["doc"],
            "lines": info["lines"],
            "classes": [[c["name"], c["lines"], c["doc"]] for c in info["classes"]],
            "functions": [[f["name"], f["lines"], f["doc"]] for f in info["functions"]],
            "imports": [],
            "planned": planned,
            **extra,
        }
        self.by_path[path] = item
        self.items.append(item)

    def plan(self, path, note, proposal, branch):
        """A module with a known path that is not in the tree (new, or only on a branch)."""
        gone = self.by_path.get(path, {}).get("gone")
        if gone and gone != proposal:  # an archived proposal named it first: the plan owns it now
            self.by_path[path].update(doc=note, proposal=proposal, branch=branch, gone="")
        elif path not in self.by_path:
            empty = {"doc": note, "lines": 0, "classes": [], "functions": []}
            self._add(f"module:{path}", path, empty, True, proposal=proposal, branch=branch)

    def known(self, path):
        """The module at ``path``, unless it is a gone path of another, archived proposal."""
        item = self.by_path.get(path)
        return None if item and item.get("gone") not in (None, "", self.archive) else item

    def plan_sketch(self, box_id, title, note, proposal):
        """A planned module whose file name is not decided: it is known by its title."""
        empty = {"doc": note, "lines": 0, "classes": [], "functions": []}
        self._add(box_id, title, empty, True, proposal=proposal, sketch=True)

    def need(self, path, where):
        if path not in self.by_path and self.archive:
            self.plan(path, "Not in the tree; the proposal is archived.", self.archive, "")
            self.by_path[path]["gone"] = self.archive
        if self.known(path) is None:
            hint = checks.suggest(path, self.by_path)
            raise ModelError(
                f"{where}: module '{path}' is not in the scanned tree (new = true?).{hint}"
            )
        return self.by_path[path]["id"]


def _local_id(entry, what, where0, seen):
    local = _need(entry, "id", f"{where0} {what}")
    where = f"{where0} {what} '{local}'"
    if not LOCAL_ID.match(local):
        raise ModelError(f"{where}: id must be lower-case letters and digits")
    _unique(seen, local, where)
    detail = entry.get("detail", "detailed")
    if detail not in DETAILS:
        raise ModelError(f"{where}: detail must be one of {DETAILS}")
    return local, where, detail


def _expand(raw, modules):
    """Stage and support entries ending in "/" name a folder: every scanned module under it that
    no more specific entry of any stage or support claims (the most specific entry wins), and
    that is not under ``ignore``."""
    ignore = raw.get("ignore", [])
    entries = [e for kind in ("stage", "support") for e in raw.get(kind, [])]
    folders = sorted({p for e in entries for p in e.get("modules", []) if p.endswith("/")}, key=len)
    files = {p for e in entries for p in e.get("modules", []) if not p.endswith("/")}
    owner = {}
    for path in modules.by_path:
        if path in files or any(path.startswith(i) or path.endswith(i) for i in ignore):
            continue
        for folder in folders:  # shortest first, so the longest match is written last
            if path.startswith(folder):
                owner[path] = folder
    for entry in entries:
        if "modules" not in entry:
            continue
        out = []
        for p in entry["modules"]:
            if not p.endswith("/"):
                out.append(p)
                continue
            mine = sorted(path for path, folder in owner.items() if folder == p)
            if not mine:
                raise ModelError(f"{entry.get('id', '?')}: folder '{p}' holds no scanned module")
            out += mine
        entry["modules"] = out


def _architecture(modules, path, raw=None):
    raw = raw if raw is not None else _read(path)
    _expand(raw, modules)
    stages, supports, seen = [], [], set()
    for entry in raw.get("stage", []):
        sid = _need(entry, "id", "stage")
        where = f"stage '{sid}'"
        if not LOCAL_ID.match(sid):
            raise ModelError(f"{where}: id must be lower-case letters and digits")
        _unique(seen, sid, where)
        mods = _need(entry, "modules", where, list)  # empty while the stage's capability is down
        stages.append(
            {
                "id": f"stage:{sid}",
                "title": _need(entry, "title", where),
                "plain": _need(entry, "plain", where),
                "modules": [modules.need(p, where) for p in mods],
                "gives": list(entry.get("gives", [])),
                **_notes(entry),
            }
        )
    if not stages:
        raise ModelError("architecture.toml: no [[stage]]")
    for entry in raw.get("support", []):
        sid = _need(entry, "id", "support")
        where = f"support '{sid}'"
        if not LOCAL_ID.match(sid):
            raise ModelError(f"{where}: id must be lower-case letters and digits")
        _unique(seen, sid, where)
        supports.append(
            {
                "id": f"support:{sid}",
                "title": _need(entry, "title", where),
                "plain": _need(entry, "plain", where),
                "modules": [modules.need(p, where) for p in _need(entry, "modules", where, list)],
                "calls": [],
                **_notes(entry),
            }
        )
    _derive_calls(modules, stages, supports)
    return stages, supports, list(raw.get("ignore", []))


def _notes(entry):
    """What every hand-written explanation may carry besides its text: the commit it was last
    checked against (see ``freshness``) and a link to a record card or theme page."""
    return {"checked": entry.get("checked", ""), "record": entry.get("record", "")}


def _derive_calls(modules, stages, supports):
    """A support calls a stage when one of its modules imports one of the stage's modules."""
    by_id = {m["id"]: m for m in modules.items}
    for support in supports:
        reached = set()
        for module_id in support["modules"]:
            reached.update(by_id[module_id]["imports"])
        targets = {modules.items[i]["id"] for i in reached}
        support["calls"] = [s["id"] for s in stages if targets & set(s["modules"])]


def _acyclic(packages, where):
    deps = {p["id"]: p["depends"] for p in packages}
    state = {}

    def visit(node, trail):
        if state.get(node) == 2:
            return
        if state.get(node) == 1:
            cycle = " -> ".join([*trail[trail.index(node) :], node])
            raise ModelError(f"{where}: package dependencies form a cycle: {cycle}")
        state[node] = 1
        for dep in deps[node]:
            visit(dep, [*trail, node])
        state[node] = 2

    for node in deps:
        visit(node, [])


def _intent(entry, key):
    return (entry.get(key) or entry.get("intent") or "").strip()


def _tracks(raw, where0):
    tracks = []
    for t in raw.get("track", []):
        tid = _need(t, "id", f"{where0} track")
        tracks.append(
            {
                "id": tid,
                "title": _need(t, "title", f"{where0} track '{tid}'"),
                "plain": _need(t, "plain", f"{where0} track '{tid}'"),
                "joint": bool(t.get("joint", False)),
            }
        )
    return tracks


def _packages(raw, where0, gid, seen, track_ids):
    packages = []
    for p in raw.get("package", []):
        local, where, detail = _local_id(p, "package", where0, seen)
        status = p.get("status", "planned")
        track = p.get("track", track_ids[0] if track_ids else None)
        if status not in STATUSES:
            raise ModelError(f"{where}: status must be one of {STATUSES}")
        if track not in track_ids:
            raise ModelError(f"{where}: unknown track '{track}'")
        work = _intent(p, "work")
        if not work:
            raise ModelError(f"{where}: needs 'work' (or 'intent' for a sketch)")
        packages.append(
            {
                "id": gid(local),
                "local": local,
                "title": _need(p, "title", where),
                "detail": detail,
                "track": track,
                "status": status,
                "depends": [gid(d) for d in p.get("depends", [])],
                "work": work,
                "evidence": p.get("evidence", ""),
                "risks": p.get("risks", ""),
                "commit": p.get("commit", ""),
                **_notes(p),
            }
        )
    pkg_ids = {p["id"] for p in packages}
    for p in packages:
        for d in p["depends"]:
            if d not in pkg_ids:
                raise ModelError(
                    f"{where0} package '{p['local']}': unknown dependency '{d}'."
                    f"{checks.suggest(d, pkg_ids)}"
                )
    _acyclic(packages, where0)
    return packages


def _touches(raw, where0, gid, pid, modules, stage_ids, pkg_ids, seen):
    def package_refs(entry, where):
        refs = [gid(x) for x in entry.get("packages", [])]
        for ref in refs:
            if ref not in pkg_ids:
                raise ModelError(f"{where}: unknown package '{ref}'")
        return refs

    touches = []
    for t in raw.get("touch", []):
        label = t.get("target") or t.get("id") or "?"
        where = f"{where0} touch '{label}'"
        if t.get("change") not in CHANGES:
            raise ModelError(f"{where}: change must be one of {CHANGES}")
        entry = {
            "change": t["change"],
            "note": t.get("note", ""),
            "today": t.get("today", ""),
            "after": t.get("after", ""),
            "packages": package_refs(t, where),
        }
        target = t.get("target")
        if target and target.startswith("stage:"):
            if target not in stage_ids:
                raise ModelError(f"{where}: unknown stage")
            entry["target"] = target
        elif t.get("new"):
            if f"stage:{t.get('stage')}" not in stage_ids:
                raise ModelError(f"{where}: a new module needs a valid 'stage'")
            if target:
                modules.plan(target, entry["note"], pid, t.get("branch", ""))
                entry["target"] = modules.need(target, where)
            else:
                local, where, _ = _local_id(t, "module", where0, seen)
                modules.plan_sketch(gid(local), _need(t, "title", where), entry["note"], pid)
                entry["target"] = gid(local)
            entry["stage"] = f"stage:{t['stage']}"
            entry["new"] = True
        else:
            entry["target"] = modules.need(_need(t, "target", where), where)
        touches.append(entry)
    return touches


def _steps(raw, where0, gid, stages, modules, touches, pkg_ids, seen):
    stage_ids = {s["id"] for s in stages}
    planned = {t["target"] for t in touches}
    steps = []
    for s in raw.get("step", []):
        local, where, detail = _local_id(s, "step", where0, seen)
        stage = s.get("stage")
        if detail == "detailed" and stage is None:
            raise ModelError(f"{where}: a detailed step needs a 'stage'")
        if stage is not None and f"stage:{stage}" not in stage_ids:
            raise ModelError(f"{where}: unknown stage '{stage}'")
        where_in = s.get("in", "proposal" if detail == "sketch" else None)
        kind = s.get("kind", "new" if detail == "sketch" else None)
        if where_in not in STEP_IN or kind not in STEP_KIND:
            raise ModelError(f"{where}: 'in' must be one of {STEP_IN}, 'kind' one of {STEP_KIND}")
        plain = _intent(s, "plain")
        if not plain:
            raise ModelError(f"{where}: needs 'plain' (or 'intent' for a sketch)")
        refs = [gid(x) for x in s.get("packages", [])]
        for ref in refs:
            if ref not in pkg_ids:
                raise ModelError(f"{where}: unknown package '{ref}'")
        ids = []
        for name in s.get("modules", []):
            found = modules.known(name) or next(
                (m for m in modules.items if m["id"] == gid(name)), None
            )
            if found is None and modules.archive:
                modules.need(name, where)
                found = modules.by_path[name]
            if found is None or (
                found["planned"] and found["id"] not in planned and not modules.archive
            ):
                raise ModelError(f"{where}: module '{name}' is neither in the tree nor a new touch")
            ids.append(found["id"])
        steps.append(
            {
                "id": gid(local),
                "local": local,
                "title": _need(s, "title", where),
                "detail": detail,
                "in": where_in,
                "kind": kind,
                "stage": f"stage:{stage}" if stage else "",
                "plain": plain,
                "today": s.get("today", ""),
                "after": s.get("after", ""),
                "packages": refs,
                "modules": ids,
                "needs": list(s.get("needs", [])),
                "gives": list(s.get("gives", [])),
                **_notes(s),
            }
        )
    return steps


def _flow(raw, where0, gid, steps):
    step_by_id = {s["id"]: s for s in steps}
    flow = {}
    for mode, allowed in (("today", ("both", "today")), ("proposal", ("both", "proposal"))):
        edges = []
        for pair in raw.get("flow", {}).get(mode, []):
            if len(pair) != 2:
                raise ModelError(f"{where0} flow.{mode}: an edge needs two step ids, got {pair}")
            for local in pair:
                step = step_by_id.get(gid(local))
                if step is None:
                    raise ModelError(f"{where0} flow.{mode}: unknown step '{local}'")
                if step["in"] not in allowed:
                    raise ModelError(f"{where0} flow.{mode}: step '{local}' is not in that flow")
            edges.append([gid(pair[0]), gid(pair[1])])
        flow[mode] = edges
    return flow


def _decisions(raw, where0, gid, seen, pkg_ids, step_ids, modules):
    decisions = []
    for d in raw.get("decision", []):
        local, where, _ = _local_id(d, "decision", where0, seen)
        before = gid(_need(d, "before", where))
        if before not in pkg_ids and before not in step_ids:
            raise ModelError(f"{where}: 'before' names no package or step")
        status = d.get("status", "open")
        if status not in ("open", "settled"):
            raise ModelError(f"{where}: status must be open or settled")
        options = d.get("options", [])
        for o in options:
            if not (isinstance(o, dict) and o.get("label") and o.get("effect")):
                raise ModelError(f"{where}: each option needs 'label' and 'effect'")
        chosen = d.get("chosen", "")
        if status == "settled" and (not chosen or not d.get("reason")):
            raise ModelError(f"{where}: a settled decision needs 'chosen' and 'reason'")
        question = _need(d, "question", where)
        decisions.append(
            {
                "id": gid(local),
                "local": local,
                "question": question,
                "title": d.get("title") or question[:70],
                "options": options,
                "decides": d.get("decides", ""),
                "before": before,
                "status": status,
                "chosen": chosen,
                "reason": d.get("reason", ""),
                "modules": [modules.need(p, where) for p in d.get("modules", [])],
                **_notes(d),
            }
        )
    return decisions


def _proposal(folder, modules, stages, root):
    pid = folder.name
    where0 = f"proposal '{pid}'"
    if not PROPOSAL_ID.match(pid) or "__" in pid or pid == "today":
        raise ModelError(f"{where0}: folder name must be lower-case letters, digits, single _")
    raw = _read(folder / "plan.toml")
    archived = raw.get("archived", False)
    if not isinstance(archived, bool):
        raise ModelError(f"{where0}: 'archived' must be true or false")
    modules.archive = pid if archived else None
    try:
        return _proposal_body(folder, raw, pid, where0, archived, modules, stages, root)
    finally:
        modules.archive = None


def _proposal_body(folder, raw, pid, where0, archived, modules, stages, root):
    """The proposal of ``raw``; an archived one (read, never extended) may name paths the tree
    no longer has: they become planned boxes of the proposal, hidden unless it is laid over."""

    def gid(local):
        return f"{pid}:{local}"

    seen = set()
    tracks = _tracks(raw, where0)
    packages = _packages(raw, where0, gid, seen, [t["id"] for t in tracks])
    pkg_ids = {p["id"] for p in packages}
    touches = _touches(raw, where0, gid, pid, modules, {s["id"] for s in stages}, pkg_ids, seen)
    steps = _steps(raw, where0, gid, stages, modules, touches, pkg_ids, seen)
    decisions = _decisions(raw, where0, gid, seen, pkg_ids, {s["id"] for s in steps}, modules)
    proposal = {
        "id": pid,
        "title": _need(raw, "title", where0),
        "summary": _need(raw, "summary", where0).strip(),
        "archived": archived,
        "tracks": tracks,
        "packages": packages,
        "steps": steps,
        "decisions": decisions,
        "flow": _flow(raw, where0, gid, steps),
        "touches": touches,
        "record": raw.get("record", ""),
    }
    proposal["warnings"] = checks.proposal_findings(proposal, stages)
    by_module = {m: s["id"] for s in stages for m in s["modules"]}
    proposal["texts"], found = material.load(folder, proposal, by_module, root)
    proposal["warnings"] += found
    return proposal


def load(root=None, architecture=None, proposals=None):
    """Return the validated data dict; raise ``ModelError`` naming the faulty entry.

    ``root`` is the repository to scan; ``architecture`` and ``proposals`` (the folder of plan
    folders) default to the ones under ``docs/designmap`` (tests pass their own)."""
    root = Path(root) if root else ROOT
    architecture = Path(architecture) if architecture else ARCHITECTURE
    proposals = Path(proposals) if proposals else PROPOSALS
    raw = _read(architecture)
    modules = _Modules(scanner.scan(root, raw.get("scan", ["src"])))
    stages, supports, ignore = _architecture(modules, architecture, raw)
    found = [_proposal(proposals / n, modules, stages, root) for n in plan_names(proposals)]
    data = {
        "meta": {"title": raw.get("title", "Design Map"), "ignore": ignore},
        "views": [{"id": f"view:{v}"} for v in VIEWS],
        "stages": stages,
        "supports": supports,
        "modules": modules.items,
        "proposals": found,
    }
    data["warnings"] = checks.unmapped_findings(modules.items, stages, supports, ignore)
    data["warnings"] += [w for p in found for w in p["warnings"]]
    data["warnings"] += checks.unanchored_findings(data) + checks.rule_findings(data)
    data["warnings"] += freshness.annotate(data, root)
    data["calls"] = None  # no function-level call snapshot in this repository
    data["fix"] = None  # nor a one-home snapshot: the page hides both parts
    archived = {p["id"] for p in found if p["archived"]}  # an archived plan is not checked
    data["warnings"] = [w for w in data["warnings"] if w["proposal"] not in archived]
    _routes(data)
    return data


def boxes(data):
    """Every citable box id in the data."""
    ids = [v["id"] for v in data["views"]]
    ids += [x["id"] for key in ("stages", "supports", "modules") for x in data[key]]
    for prop in data["proposals"]:
        ids.append(f"proposal:{prop['id']}")
        ids += [x["id"] for x in prop["packages"] + prop["steps"] + prop["decisions"]]
    return ids


def _routes(data):
    """Map route -> id for every box; refuse collisions, doubled hyphens, reserved names."""
    table = {}
    for box in boxes(data):
        route = route_of(box)
        if "--" in route or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", route):
            raise ModelError(f"box '{box}': route '{route}' is not plain letters, digits, hyphens")
        if route in FORBIDDEN or route.startswith("comment-"):
            raise ModelError(f"box '{box}': route '{route}' is reserved")
        if table.setdefault(route, box) != box:
            raise ModelError(f"boxes '{table[route]}' and '{box}' share the route '{route}'")
    return table


def routes(data):
    """Route -> box id (the page rebuilds the same table in the browser)."""
    return _routes(data)


def referenced(data):
    """Ids of modules the page can reach: named by a stage, support, step or touch."""
    ids = set()
    for item in data["stages"] + data["supports"]:
        ids.update(item["modules"])
    for prop in data["proposals"]:
        for step in prop["steps"]:
            ids.update(step["modules"])
        ids.update(t["target"] for t in prop["touches"] if not t["target"].startswith("stage:"))
    return ids


def check(data):
    """Every id the data mentions resolves to a box (raises ``ModelError``)."""
    known = set(boxes(data))
    table = routes(data)
    mentioned = []
    for item in data["stages"] + data["supports"]:
        mentioned += item["modules"] + item.get("calls", [])
    for prop in data["proposals"]:
        for step in prop["steps"]:
            mentioned += [
                *([step["stage"]] if step["stage"] else []),
                *step["modules"],
                *step["packages"],
            ]
        for package in prop["packages"]:
            mentioned += package["depends"]
        mentioned += [d["before"] for d in prop["decisions"]]
        for edges in prop["flow"].values():
            mentioned += [i for pair in edges for i in pair]
        for touch in prop["touches"]:
            mentioned += [
                touch["target"],
                *touch["packages"],
                *([touch["stage"]] if "stage" in touch else []),
            ]
    for ref in mentioned:
        if ref not in known:
            raise ModelError(f"data mentions '{ref}', which is not a box")
    for module in data["modules"]:
        for index in module["imports"]:
            if not 0 <= index < len(data["modules"]):
                raise ModelError(f"module '{module['id']}': import index {index} out of range")
    return table
