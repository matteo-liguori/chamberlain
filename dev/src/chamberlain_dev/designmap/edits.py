# pyright: basic
"""The plan editor: change proposal files through commands, never by typing TOML.

Commands (one per call, or one per line of a batch file, the same syntax):

    new NAME --title T [--summary S] [--replace] [--bare]
    add NAME track|package|step|decision ID key=value ... [--after ID]
    add NAME touch key=value ... [--after TARGET]
    set NAME key=value ...                      the proposal header
    set NAME:ID | NAME:track:ID | NAME:touch:TARGET[#2] key=value ...
    remove NAME:ID | NAME:track:ID | NAME:touch:TARGET[#2]
    flow NAME today|proposal add|remove a>b c>d
    option NAME:ID add label=... effect=... | remove LABEL | replace LABEL label=... effect=...
    report NAME:ID FILE [--keep] | --template | --remove    the end-of-work report of a node
    attach NAME:ID FILE [--name N] [--keep] [--replace]      a file that belongs to a node
    attach NAME FILE --rules --applies p3,stage:solve [--keep] [--replace]   a rules file
    remove NAME:docs/ID/FILE | NAME:rules/FILE               take an attachment out again

A plan is a folder (``material``): ``report`` and ``attach`` move a text file into it (the source
is removed unless ``--keep``). All edits of one call or batch are applied in memory, written once in one canonical layout
(``tomlwrite``), and checked once by loading the whole map; any failure restores every file.
A value is exactly the text after ``key=``; in a list value items are separated by commas, a
comma inside an item is written ``\\,``. ``key=`` with nothing after it removes the key.
"""

import re
import shlex
import tomllib
from pathlib import Path

from chamberlain_dev.designmap import freshness, material, model, tomlwrite

ID = re.compile(r"^[a-z][a-z0-9]*$")
KINDS = ("track", "package", "step", "decision")
STRING, LIST, BOOL = "s", "l", "b"
FIELDS = {
    "header": {"title": STRING, "summary": STRING, "record": STRING, "archived": BOOL},
    "track": {"title": STRING, "plain": STRING, "joint": BOOL},
    "package": {
        "title": STRING,
        "detail": STRING,
        "status": STRING,
        "track": STRING,
        "depends": LIST,
        "work": STRING,
        "intent": STRING,
        "evidence": STRING,
        "risks": STRING,
        "commit": STRING,
        "record": STRING,
    },
    "step": {
        "title": STRING,
        "detail": STRING,
        "stage": STRING,
        "in": STRING,
        "kind": STRING,
        "plain": STRING,
        "intent": STRING,
        "today": STRING,
        "after": STRING,
        "packages": LIST,
        "modules": LIST,
        "needs": LIST,
        "gives": LIST,
        "record": STRING,
    },
    "decision": {
        "title": STRING,
        "question": STRING,
        "decides": STRING,
        "before": STRING,
        "status": STRING,
        "chosen": STRING,
        "reason": STRING,
        "modules": LIST,
        "record": STRING,
    },
    "touch": {
        "target": STRING,
        "id": STRING,
        "title": STRING,
        "change": STRING,
        "new": BOOL,
        "stage": STRING,
        "branch": STRING,
        "note": STRING,
        "today": STRING,
        "after": STRING,
        "packages": LIST,
    },
}
TEXT = {
    "title",
    "summary",
    "plain",
    "intent",
    "work",
    "evidence",
    "risks",
    "today",
    "after",
    "question",
    "reason",
    "chosen",
    "note",
}  # changing one of these means the text must be checked against the code again


class EditError(ValueError):
    """A command is wrong; the message says which and why."""


def split_list(text):
    """Items of a list value: commas separate, ``\\,`` is a comma inside an item."""
    items, current, i = [], "", 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text) and text[i + 1] in ",\\":
            current += text[i + 1]
            i += 2
        elif text[i] == ",":
            items.append(current)
            current, i = "", i + 1
        else:
            current += text[i]
            i += 1
    items.append(current)
    return [item.strip() for item in items if item.strip()]


def _without_flag(raw):
    return {key: value for key, value in raw.items() if key != "archived"}


class Session:
    """The plan files touched by one call, in memory, until everything has passed."""

    def __init__(self, proposals, root):
        self.dir, self.root = Path(proposals), root
        self.plans, self.before = {}, {}
        self.files, self.files_before = {}, {}

    def path(self, name):
        return model.plan_file(self.dir, name)

    def plan(self, name):
        if name not in self.plans:
            path = self.path(name)
            if not path.exists():
                raise EditError(
                    f"no proposal '{name}' (known: {', '.join(self.names()) or 'none'})"
                )
            self.before.setdefault(name, path.read_text(encoding="utf-8"))
            self.plans[name] = tomllib.loads(self.before[name])
        return self.plans[name]

    def names(self):
        return sorted(p.parent.name for p in self.dir.glob("*/plan.toml"))

    def refuse_archived(self):
        """An archived proposal is read, never extended: only its 'archived' flag may change."""
        for name, raw in self.plans.items():
            was = tomllib.loads(self.before[name]) if self.before.get(name) else {}
            folder = self.path(name).parent
            touched = any(folder in Path(path).parents for path in self.files)
            if was.get("archived") and (touched or _without_flag(raw) != _without_flag(was)):
                raise EditError(f"{name} is archived: nothing in it may change but 'archived'")

    def create(self, name, raw, replace):
        path = self.path(name)
        if path.exists() and not replace:
            raise EditError(f"{name}/plan.toml exists already (use --replace to start it over)")
        self.before.setdefault(name, path.read_text(encoding="utf-8") if path.exists() else None)
        self.plans[name] = raw

    def read_source(self, source):
        """The text of a file to move into a plan; it is removed at the end unless kept."""
        path = Path(source)
        if not path.is_file():
            raise EditError(f"'{source}' is not a file")
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            raise EditError(f"'{source}' is not UTF-8 text") from error

    def put(self, path, text):
        """Write a plan file (``None`` deletes it) when everything has passed."""
        path = Path(path)
        if path not in self.files_before:
            self.files_before[path] = path.read_text(encoding="utf-8") if path.exists() else None
        self.files[path] = text

    def current(self, path):
        """The text a plan file will have (``None`` when it is absent or deleted)."""
        path = Path(path)
        if path in self.files:
            return self.files[path]
        return path.read_text(encoding="utf-8") if path.exists() else None

    def write(self):
        for name, raw in self.plans.items():
            path = self.path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(tomlwrite.document(raw), encoding="utf-8", newline="")
        for path, text in self.files.items():
            if text is None:
                path.unlink(missing_ok=True)
                self.prune(path)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8", newline="")

    def prune(self, path):
        """Remove the empty folders above ``path``, up to (not including) the plans folder."""
        for folder in path.parents:
            if folder == self.dir or not folder.is_relative_to(self.dir):
                break
            try:
                folder.rmdir()
            except OSError:
                break

    def restore(self):
        for name, text in self.before.items():
            path = self.path(name)
            if text is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(text, encoding="utf-8", newline="")
        for path, text in self.files_before.items():
            if text is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8", newline="")
        for path in [*self.files_before, *(self.path(n) for n in self.before)]:
            self.prune(path)  # folders this call made and left empty

    def head(self):
        commit = freshness.newest_commit(self.root, ["."])
        if not commit:
            raise EditError("commit=HEAD needs git")
        return commit


def cast(session, kind, key, text):
    """The typed value of ``key=text`` for an entry of ``kind``; ``None`` removes the key."""
    spec = FIELDS[kind].get(key)
    if spec is None:
        raise EditError(f"a {kind} has no field '{key}' (fields: {', '.join(FIELDS[kind])})")
    if text == "":
        return None
    if spec == LIST:
        return split_list(text)
    if spec == BOOL:
        if text not in ("true", "false"):
            raise EditError(f"'{key}' must be true or false, not '{text}'")
        return text == "true"
    return session.head() if (key == "commit" and text == "HEAD") else text


def pairs(args):
    """``key=value`` tokens -> ``[(key, value)]``; anything else is an error."""
    out = []
    for token in args:
        key, sep, value = token.partition("=")
        if not sep or not re.fullmatch(r"[a-z_]+", key):
            raise EditError(f"'{token}' is not key=value")
        out.append((key, value))
    return out


def take_option(args, flag):
    """Remove ``flag VALUE`` from ``args``; return the value (or ``None``)."""
    if flag not in args:
        return None
    at = args.index(flag)
    if at + 1 >= len(args):
        raise EditError(f"{flag} needs a value")
    value = args[at + 1]
    del args[at : at + 2]
    return value


def touch_key(touch):
    return touch.get("target") or touch.get("id") or ""


def find(raw, kind, ident):
    """The entry itself (``None`` when there is none); touches are ``TARGET`` or ``TARGET#2``."""
    if kind == "touch":
        base, _, nth = ident.partition("#")
        matches = [t for t in raw.get("touch", []) if touch_key(t) == base]
        index = int(nth) - 1 if nth.isdigit() else 0
        return matches[index] if 0 <= index < len(matches) else None
    return next((e for e in raw.get(kind, []) if e.get("id") == ident), None)


def resolve(session, target):
    """``(proposal name, kind, ident, raw)`` of a target such as ``NAME:p3``."""
    name, _, rest = target.partition(":")
    raw = session.plan(name)
    if not rest:
        return name, "header", name, raw
    head, _, tail = rest.partition(":")
    if head in ("track", "touch") and tail:
        return name, head, tail, raw
    for kind in ("package", "step", "decision"):
        if find(raw, kind, rest):
            return name, kind, rest, raw
    known = [e["id"] for kind in ("package", "step", "decision") for e in raw.get(kind, [])]
    raise EditError(f"'{target}' is nothing in {name} (ids: {', '.join(known) or 'none'})")


def apply_fields(session, kind, entry, given):
    """Write ``given`` onto ``entry``; text that changed drops the entry's ``checked``."""
    changed_text = False
    for key, value in given:
        new = cast(session, kind, key, value)
        if new is None:
            entry.pop(key, None)
        else:
            changed_text |= key in TEXT and entry.get(key) != new
            entry[key] = new
    if changed_text and "checked" not in dict(given):
        entry.pop("checked", None)


def op_new(session, args):
    args = list(args)
    title, summary = take_option(args, "--title"), take_option(args, "--summary")
    replace, bare = "--replace" in args, "--bare" in args
    args = [a for a in args if a not in ("--replace", "--bare")]
    if len(args) != 1 or not title:
        raise EditError("usage: new NAME --title T [--summary S] [--replace] [--bare]")
    name = args[0]
    if not model.PROPOSAL_ID.match(name) or "__" in name or name == "today":
        raise EditError("the name must be lower-case letters, digits and single underscores")
    raw = {"title": title, "summary": summary or "To be written: what changes, and why."}
    if not bare:
        raw["track"] = [{"id": "A", "title": "Main track", "plain": "Who or what does this work."}]
    session.create(name, raw, replace)
    return f"new proposal {name}" + (" (started over)" if replace else "")


def op_add(session, args):
    args = list(args)
    after = take_option(args, "--after")
    if len(args) < 2:
        raise EditError(
            "usage: add NAME track|package|step|decision ID key=value ... | add NAME touch key=value ..."
        )
    name, kind, rest = args[0], args[1], args[2:]
    raw = session.plan(name)
    if kind not in (*KINDS, "touch"):
        raise EditError(f"cannot add a '{kind}' (kinds: {', '.join((*KINDS, 'touch'))})")
    entry = {}
    if kind != "touch":
        if not rest or "=" in rest[0]:
            raise EditError(f"add {kind} needs an id first")
        ident, rest = rest[0], rest[1:]
        if kind != "track" and not ID.match(ident):
            raise EditError(f"id '{ident}' must be lower-case letters and digits")
        taken = {e["id"] for k in ("package", "step", "decision") for e in raw.get(k, [])}
        if (kind == "track" and find(raw, "track", ident)) or (kind != "track" and ident in taken):
            raise EditError(f"{name} has '{ident}' already")
        entry["id"] = ident
    apply_fields(session, kind, entry, pairs(rest))
    items = raw.setdefault(kind, [])
    where = len(items)
    if after:
        anchor = find(raw, kind, after)
        if anchor is None:
            raise EditError(f"--after names no {kind} '{after}'")
        where = items.index(anchor) + 1
    items.insert(where, entry)
    return f"added {kind} {entry.get('id') or touch_key(entry)} to {name}"


def op_set(session, args):
    if len(args) < 2:
        raise EditError("usage: set TARGET key=value ...")
    name, kind, ident, raw = resolve(session, args[0])
    entry = raw if kind == "header" else find(raw, kind, ident)
    if entry is None:
        raise EditError(f"'{args[0]}' is nothing in {name}")
    apply_fields(session, kind, entry, pairs(args[1:]))
    return f"set {args[0]}: " + ", ".join(key for key, _ in pairs(args[1:]))


def references(raw, kind, ident, entry):
    """Everything else in the proposal that still refers to the entry."""
    found = []
    if kind == "package":
        found += [
            f"package {p['id']} depends on it"
            for p in raw.get("package", [])
            if ident in p.get("depends", [])
        ]
        found += [
            f"step {s['id']} lists it"
            for s in raw.get("step", [])
            if ident in s.get("packages", [])
        ]
        found += [
            f"a touch of {touch_key(t)} lists it"
            for t in raw.get("touch", [])
            if ident in t.get("packages", [])
        ]
        found += [
            f"decision {d['id']} blocks it"
            for d in raw.get("decision", [])
            if d.get("before") == ident
        ]
    elif kind == "step":
        found += [
            f"decision {d['id']} blocks it"
            for d in raw.get("decision", [])
            if d.get("before") == ident
        ]
        found += [
            f"a {m} flow arrow uses it"
            for m, pairs_ in raw.get("flow", {}).items()
            for p in pairs_
            if ident in p
        ]
    elif kind == "track":
        found += [
            f"package {p['id']} is in it" for p in raw.get("package", []) if p.get("track") == ident
        ]
    elif kind == "touch":
        key = touch_key(entry)
        found += [
            f"step {s['id']} uses it as a module"
            for s in raw.get("step", [])
            if key in s.get("modules", [])
        ]
    return found


def material_references(session, name, ident):
    """The report and attachments of a node, which would be left without an owner."""
    folder = session.dir / name
    found = []
    if (folder / "reports" / f"{ident}.md").exists():
        found.append(f"it has a report (report {name}:{ident} --remove)")
    found += [
        f"{p.relative_to(folder).as_posix()} is attached to it (remove {name}:{p.relative_to(folder).as_posix()})"
        for p in sorted((folder / "docs" / ident).glob("*.md"))
    ]
    return found


def op_remove(session, args):
    if len(args) != 1:
        raise EditError(
            "usage: remove NAME:ID | NAME:track:ID | NAME:touch:TARGET | NAME:docs/ID/FILE"
        )
    if args[0].partition(":")[2].startswith(("docs/", "rules/")):
        return op_unattach(session, args)
    name, kind, ident, raw = resolve(session, args[0])
    entry = None if kind == "header" else find(raw, kind, ident)
    if entry is None:
        raise EditError(f"'{args[0]}' is nothing to remove")
    base = ident.partition("#")[0] if kind == "touch" else ident
    if kind == "touch" and sum(touch_key(t) == base for t in raw["touch"]) > 1:
        refs = []  # another touch of the same module still stands for it
    else:
        refs = references(raw, kind, ident, entry)
    if kind in ("package", "step", "decision"):
        refs += material_references(session, name, ident)
    if refs:
        raise EditError(f"cannot remove {args[0]}: " + "; ".join(refs))
    raw[kind] = [e for e in raw[kind] if e is not entry]
    if not raw[kind]:
        del raw[kind]
    return f"removed {args[0]}"


def op_flow(session, args):
    if len(args) < 3 or args[1] not in ("today", "proposal") or args[2] not in ("add", "remove"):
        raise EditError("usage: flow NAME today|proposal add|remove a>b c>d")
    raw = session.plan(args[0])
    arrows = raw.setdefault("flow", {}).setdefault(args[1], [])
    for token in args[3:]:
        a, sep, b = token.partition(">")
        if not sep or not a or not b:
            raise EditError(f"'{token}' is not an arrow a>b")
        if args[2] == "add":
            if [a, b] not in arrows:
                arrows.append([a, b])
        elif [a, b] in arrows:
            arrows.remove([a, b])
        else:
            raise EditError(f"the {args[1]} flow has no arrow {token}")
    return f"flow {args[1]} {args[2]} {' '.join(args[3:])}"


def op_option(session, args):
    if len(args) < 3 or args[1] not in ("add", "remove", "replace"):
        raise EditError(
            "usage: option NAME:ID add label=.. effect=.. | remove LABEL | replace LABEL label=.. effect=.."
        )
    _name, kind, ident, raw = resolve(session, args[0])
    entry = find(raw, kind, ident) if kind == "decision" else None
    if entry is None:
        raise EditError(f"'{args[0]}' is not a decision")
    options = entry.setdefault("options", [])
    action, rest = args[1], args[2:]
    if action == "add":
        new = dict(pairs(rest))
        if not new.get("label") or not new.get("effect") or set(new) - {"label", "effect"}:
            raise EditError("an option needs label=... and effect=... (nothing else)")
        if any(o["label"] == new["label"] for o in options):
            raise EditError(f"{args[0]} has an option '{new['label']}' already")
        options.append(new)
        return f"added option '{new['label']}' to {args[0]}"
    label = rest[0]
    old = next((o for o in options if o["label"] == label), None)
    if old is None:
        raise EditError(
            f"{args[0]} has no option '{label}' (options: {', '.join(o['label'] for o in options) or 'none'})"
        )
    if action == "remove":
        options.remove(old)
        if not options:
            del entry["options"]
        return f"removed option '{label}' from {args[0]}"
    for key, value in pairs(rest[1:]):
        if key not in ("label", "effect") or not value:
            raise EditError("replace changes label=... and/or effect=... only")
        old[key] = value
    return f"replaced option '{label}' of {args[0]}"


def node_ids(raw):
    """Local ids of the packages, steps and decisions of a plan."""
    return {e["id"] for k in ("package", "step", "decision") for e in raw.get(k, [])}


def split_flags(args, flags=(), valued=()):
    """``(positional, {flag: value or True})`` of an argument list."""
    args, given = list(args), {}
    for flag in valued:
        value = take_option(args, flag)
        if value is not None:
            given[flag] = value
    for flag in flags:
        if flag in args:
            args.remove(flag)
            given[flag] = True
    unknown = [a for a in args if a.startswith("--")]
    if unknown:
        raise EditError(f"unknown option {unknown[0]}")
    return args, given


def op_report(session, args):
    args, given = split_flags(args, ("--keep", "--template", "--remove"))
    if len(args) < 1 or (
        len(args) != 2 and not given.get("--template") and not given.get("--remove")
    ):
        raise EditError(
            "usage: report NAME:ID FILE [--keep] | report NAME:ID --template | --remove"
        )
    if given.get("--template"):
        return material.report_template()
    name, _, local = args[0].partition(":")
    raw = session.plan(name)
    if local not in node_ids(raw):
        raise EditError(f"'{args[0]}' is not a package, step or decision of {name}")
    path = session.dir / name / "reports" / f"{local}.md"
    if given.get("--remove"):
        if session.current(path) is None:
            raise EditError(f"{args[0]} has no report")
        session.put(path, None)
        return f"removed the report of {args[0]}"
    text = session.read_source(args[1])
    try:
        material.check_report(text)
    except material.MaterialError as error:
        raise EditError(f"{args[1]}: {error}") from error
    session.put(path, text if text.endswith("\n") else text + "\n")
    if not given.get("--keep") and Path(args[1]).resolve() != path.resolve():
        session.put(Path(args[1]), None)
    return f"report of {args[0]} written to {name}/reports/{local}.md"


def op_attach(session, args):
    args, given = split_flags(args, ("--keep", "--replace", "--rules"), ("--name", "--applies"))
    if len(args) != 2:
        raise EditError(
            "usage: attach NAME:ID FILE [--name N] [--keep] [--replace] | "
            "attach NAME FILE --rules --applies p3,stage:solve"
        )
    target, source = args
    name, _, local = target.partition(":")
    raw = session.plan(name)
    text = session.read_source(source)
    base = given.get("--name") or Path(source).name
    if not base.endswith(".md") or "/" in base:
        raise EditError(f"the attachment must be a Markdown file name ending in .md, not '{base}'")
    if given.get("--rules"):
        if local:
            raise EditError("a rules file belongs to the plan: attach NAME FILE --rules ...")
        wanted = [x.strip() for x in given.get("--applies", "").split(",") if x.strip()]
        if wanted:
            text = material.with_applies(text, wanted)
        known = node_ids(raw) | {"all"}
        if not material.applies_to(text):
            raise EditError("a rules file says what it is about: --applies p3,stage:solve (or all)")
        for item in material.applies_to(text):
            if item not in known and not item.startswith("stage:"):
                raise EditError(f"'{item}' is neither a node of {name}, a stage nor 'all'")
        path = session.dir / name / "rules" / base
        where = f"{name}/rules/{base}"
    else:
        if local not in node_ids(raw):
            raise EditError(f"'{target}' is not a package, step or decision of {name}")
        path = session.dir / name / "docs" / local / base
        where = f"{name}/docs/{local}/{base}"
    same = Path(source).resolve() == path.resolve()
    if session.current(path) is not None and not given.get("--replace") and not same:
        raise EditError(f"{where} exists already (--replace to overwrite it)")
    session.put(path, text)
    if not given.get("--keep") and not same:
        session.put(Path(source), None)
    return f"attached {Path(source).name} as {where}"


def op_unattach(session, args):
    name, _, rest = args[0].partition(":")
    session.plan(name)
    path = session.dir / name / rest
    if session.current(path) is None:
        raise EditError(f"'{args[0]}' is not a file of the plan")
    session.put(path, None)
    return f"removed {args[0]}"


COMMANDS = {
    "new": op_new,
    "add": op_add,
    "set": op_set,
    "remove": op_remove,
    "flow": op_flow,
    "option": op_option,
    "report": op_report,
    "attach": op_attach,
}


def parse_batch(text):
    """``[(line number, argv)]`` of a batch file: one command per line, lines starting with ``#`` are comments."""
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue  # a comment line; a # inside a line is part of the text (TARGET#2)
        try:
            argv = shlex.split(line)
        except ValueError as error:
            raise EditError(f"line {number}: {error}") from error
        if argv:
            out.append((number, argv))
    return out


def execute(commands, proposals, root, architecture=None):
    """Run ``[(line, argv)]``; write once, check once, restore everything on any failure.

    Returns the messages and the freshly loaded map data."""
    session = Session(proposals, root)
    messages = []
    try:
        for number, argv in commands:
            if argv[0] not in COMMANDS:
                raise EditError(
                    f"line {number}: '{argv[0]}' is not an editor command ({', '.join(COMMANDS)})"
                )
            try:
                messages.append(COMMANDS[argv[0]](session, argv[1:]))
            except EditError as error:
                raise EditError(f"line {number}: {error}") from error
        session.refuse_archived()
        session.write()
        data = model.load(root, architecture, proposals)
    except (EditError, model.ModelError) as error:
        session.restore()
        if isinstance(error, model.ModelError):
            raise model.ModelError(f"{error} (nothing was changed)") from error
        raise
    return messages, data


def show(proposals, target):
    """One entry as the editor reads it (canonical TOML)."""
    session = Session(proposals, None)
    name, kind, ident, raw = resolve(session, target)
    if kind == "header":
        return "\n".join(
            f"{k} = {tomlwrite.text(raw[k])}" for k in tomlwrite.HEADER_KEYS if k in raw
        )
    entry = find(raw, kind, ident)
    if entry is None:
        raise EditError(f"'{target}' is nothing in {name}")
    return "\n".join(tomlwrite.entry_lines(kind, entry))


def listing(proposals, name):
    """Every id of a proposal by kind, with its status, so a plan can be reviewed unopened."""
    raw = Session(proposals, None).plan(name)
    folder = Path(proposals) / name
    lines = [f"{name}: {raw.get('title', '')}"]
    for kind in KINDS:
        for entry in raw.get(kind, []):
            state = entry.get("status") or entry.get("detail") or ""
            marks = ("report " if (folder / "reports" / f"{entry['id']}.md").exists() else "") + (
                f"docs:{n}"
                if (n := len(list((folder / "docs" / entry["id"]).glob("*.md"))))
                else ""
            )
            lines.append(
                f"  {kind:<9} {entry['id']:<10} {state:<12} {entry.get('title', '')}"
                + (f"  [{marks.strip()}]" if marks else "")
            )
    for touch in raw.get("touch", []):
        lines.append(
            f"  {'touch':<9} {touch_key(touch):<10} {touch.get('change', ''):<12} {', '.join(touch.get('packages', []))}"
        )
    for mode, arrows in raw.get("flow", {}).items():
        lines.append(f"  flow {mode}: " + ", ".join(f"{a}>{b}" for a, b in arrows))
    rules = sorted((folder / "rules").glob("*.md"))
    lines += [f"  rules     {p.name}" for p in rules]
    return "\n".join(lines)
