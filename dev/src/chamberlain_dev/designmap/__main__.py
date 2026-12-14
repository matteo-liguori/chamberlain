# pyright: basic
"""The design map: ``python -m chamberlain_dev.designmap COMMAND`` from the repository root.

(no command)         build the one-file page:  --out FILE  [--artifact]
--check              validate and print what is worth a look, with what to do about it
format               the proposal file format on one screen
new NAME --title T   a starter proposal that already passes
set ID key=value...  change one entry in place, e.g.  set whatsapp:s1 status=done commit=HEAD
confirm ID... | --all  record that an explanation was re-read against the code
"""

import argparse
import sys
from collections import defaultdict
from pathlib import Path

from chamberlain_dev.designmap import build, checks, confirm, edits, material, model, plan


def _fail(error):
    raise SystemExit(f"error: {error}") from error


def report(data, kind=None, proposal=None):
    """Print the findings grouped by kind, each with a hint on what to do."""
    rows = [
        w
        for w in data["warnings"]
        if (not kind or w["kind"] == kind) and (not proposal or w["proposal"] in ("", proposal))
    ]
    groups = defaultdict(list)
    for w in rows:
        groups[w["kind"]].append(w)
    for name, items in groups.items():
        print(f"\n[{name}] {len(items)}: {checks.HINTS.get(name, '')}")
        for w in items[:12]:
            print(f"  - {w['text']}  ({w['ref']})")
        if len(items) > 12:
            print(f"  ... and {len(items) - 12} more (--kind {name} shows all)")
    print(
        f"\n{len(data['modules'])} modules, {len(data['proposals'])} proposals, "
        f"{len(rows)} findings above (none of them stops anything)"
    )


def _confirm(argv):
    parser = argparse.ArgumentParser(prog="python -m chamberlain_dev.designmap confirm")
    parser.add_argument("ids", nargs="*", help="box ids, e.g. stage:sources whatsapp:s1")
    parser.add_argument("--all", action="store_true", help="every explanation")
    args = parser.parse_args(argv)
    if not args.ids and not args.all:
        parser.error("name the ids to confirm, or --all")
    try:
        done = confirm.run(args.ids, everything=args.all)
    except model.ModelError as error:
        _fail(error)
    for box, commit in done.items():
        print(f"{box}: checked = {commit}")


def _set(argv):
    parser = argparse.ArgumentParser(prog="python -m chamberlain_dev.designmap set")
    parser.add_argument(
        "id", help="NAME, NAME:ID, NAME:track:ID, NAME:touch:TARGET, stage:ID or support:ID"
    )
    parser.add_argument(
        "pairs", nargs="+", help="key=value (commit=HEAD records the current commit)"
    )
    args = parser.parse_args(argv)
    try:
        fields, findings = plan.set_fields(args.id, args.pairs)
    except (model.ModelError, plan.tomledit.TomlEditError) as error:
        _fail(error)
    print(f"{args.id}: " + ", ".join(f"{k}={v}" for k, v in fields.items()))
    for w in findings:
        print(f"  worth a look [{w['kind']}]: {w['text']}  -> {checks.HINTS.get(w['kind'], '')}")


def _run_editor(commands):
    try:
        messages, data = edits.execute(commands, plan.PROPOSALS, plan.ROOT, plan.ARCHITECTURE)
    except (edits.EditError, model.ModelError) as error:
        _fail(error)
    for message in messages:
        print(message)
    names = {argv[1].split(":")[0] for _n, argv in commands if len(argv) > 1}
    own = [w for w in data["warnings"] if w["proposal"] in names]
    print(
        f"checked: {len(data['warnings'])} findings in the whole map, {len(own)} about "
        f"{', '.join(sorted(names))} (--check lists them)"
    )


def _edit(command):
    return lambda argv: _run_editor([(1, [command, *argv])])


def _apply(argv):
    parser = argparse.ArgumentParser(prog="python -m chamberlain_dev.designmap apply")
    parser.add_argument("file", help="a batch file, or - for standard input")
    args = parser.parse_args(argv)
    text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
    try:
        commands = edits.parse_batch(text)
    except edits.EditError as error:
        _fail(error)
    _run_editor(commands)


def _show(argv):
    full = "--full" in argv
    argv = [a for a in argv if a != "--full"]
    if len(argv) != 1:
        _fail("usage: show NAME:ID [--full]  |  show NAME:docs/ID/FILE")
    name, _, rest = argv[0].partition(":")
    try:
        if rest.startswith(("docs/", "rules/")):
            print((plan.PROPOSALS / name / rest).read_text(encoding="utf-8"))
            return
        print(edits.show(plan.PROPOSALS, argv[0]))
        data = model.load()
    except (edits.EditError, OSError, model.ModelError) as error:
        _fail(error)
    for prop in data["proposals"]:
        for node in prop["packages"] + prop["steps"] + prop["decisions"]:
            if node["id"] == argv[0]:
                print("\n" + material.describe(prop, prop["texts"], node, full))


def _list(argv):
    try:
        print(edits.listing(plan.PROPOSALS, argv[0]))
    except (edits.EditError, IndexError) as error:
        _fail(error or "usage: list NAME")


COMMANDS = {
    "confirm": _confirm,
    "set": _set,
    "new": _edit("new"),
    "add": _edit("add"),
    "remove": _edit("remove"),
    "flow": _edit("flow"),
    "option": _edit("option"),
    "report": _edit("report"),
    "attach": _edit("attach"),
    "apply": _apply,
    "show": _show,
    "list": _list,
}


def main():
    if sys.argv[1:2] == ["format"]:
        print(plan.format_text())
        return
    if sys.argv[1:2] and sys.argv[1] in COMMANDS:
        return COMMANDS[sys.argv[1]](sys.argv[2:])
    parser = argparse.ArgumentParser(
        prog="python -m chamberlain_dev.designmap",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--out", type=Path, default=model.MAP / "dist" / "index.html")
    parser.add_argument(
        "--artifact", action="store_true", help="write the bare page for the Artifact tool"
    )
    parser.add_argument("--check", action="store_true", help="validate the model, write nothing")
    parser.add_argument("--kind", help="with --check: only this kind of finding")
    parser.add_argument(
        "--proposal", help="with --check: only this proposal (and findings about the code)"
    )
    args = parser.parse_args()
    if args.check:
        try:
            data = model.load()
            model.check(data)
        except model.ModelError as error:
            _fail(error)
        report(data, args.kind, args.proposal)
        return
    try:
        size = build.write(args.out, artifact=args.artifact)
    except model.ModelError as error:
        _fail(error)
    print(f"wrote {args.out} ({size / 1000:.0f} kB)")


main()
