# pyright: basic
"""Entry points of the plan tools: ``new``, ``set``, ``format`` (the editing itself is ``edits``).

Proposal files are changed only through ``edits`` (canonical layout, checked once, restored on
failure). The hand-written ``architecture.toml`` keeps its comments: ``set stage:ID`` and
``set support:ID`` change one line of it in place.
"""

from pathlib import Path

from chamberlain_dev.designmap import edits, model, tomledit

ROOT = model.ROOT
ARCHITECTURE = model.ARCHITECTURE
PROPOSALS = model.PROPOSALS
ARCHITECTURE_FIELDS = {"stage": {"title", "plain"}, "support": {"title", "plain"}}


def _paths(root, architecture, proposals):
    root = Path(root) if root else model.ROOT
    architecture = Path(architecture) if architecture else model.ARCHITECTURE
    proposals = Path(proposals) if proposals else model.PROPOSALS
    return root, architecture, proposals


def _set_architecture(box, pairs, root, architecture, proposals):
    data = model.load(root, architecture, proposals)
    table, _, local = box.partition(":")
    if box not in {x["id"] for x in data[table + "s"]}:
        known = ", ".join(x["id"] for x in data[table + "s"])
        raise model.ModelError(f"no {table} '{local}' (ids: {known})")
    fields = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or key not in ARCHITECTURE_FIELDS[table]:
            allowed = sorted(ARCHITECTURE_FIELDS[table])
            raise model.ModelError(f"a {table} has settable {allowed}, not '{pair}'")
        fields[key] = value
    original = architecture.read_text(encoding="utf-8")
    new, found = tomledit.edit(original, {(table, local): fields})
    if not found:
        raise model.ModelError(f"{architecture.name}: no [[{table}]] with id '{local}' found")
    architecture.write_text(new, encoding="utf-8", newline="")
    try:
        data = model.load(root, architecture, proposals)
    except model.ModelError:
        architecture.write_text(original, encoding="utf-8", newline="")
        raise
    return fields, [w for w in data["warnings"] if w["ref"] == box]


def set_fields(box, pairs, root=None, architecture=None, proposals=None):
    """Apply ``key=value`` pairs to one entry; returns the fields and the findings about it."""
    root, architecture, proposals = _paths(root, architecture, proposals)
    if box.startswith(("stage:", "support:")):
        return _set_architecture(box, pairs, root, architecture, proposals)
    try:
        _messages, data = edits.execute([(1, ["set", box, *pairs])], proposals, root, architecture)
    except edits.EditError as error:
        raise model.ModelError(str(error)) from error
    return dict(edits.pairs(pairs)), [w for w in data["warnings"] if w["ref"] == box]


def new_proposal(
    name, title, proposals=None, root=None, architecture=None, replace=False, bare=False
):
    """Start a proposal (``replace`` starts an existing one over); returns its file."""
    root, architecture, proposals = _paths(root, architecture, proposals)
    args = ["new", name, "--title", title]
    args += (["--replace"] if replace else []) + (["--bare"] if bare else [])
    try:
        edits.execute([(1, args)], proposals, root, architecture)
    except edits.EditError as error:
        raise model.ModelError(str(error)) from error
    return model.plan_file(proposals, name)


def format_text():
    """The proposal format and the editor on one screen; the allowed words come from the checker."""

    def pick(values):
        return " | ".join(values)

    return f"""A plan is one folder, docs/designmap/proposals/NAME/, that owns every piece of it once:

  plan.toml          the spine, written only by the editor (below), in one canonical layout
  reports/ID.md      end-of-work report of package/step/decision ID, three layers:
                     ## In plain words | ## Headline results | ## Technical detail
  docs/ID/*.md       derivations, specs, results, hand-overs that belong to node ID
  rules/*.md         rules and procedure that are not about one node; the line
                     "Applies to: p3, stage:solve" (or "all") links them to nodes and stages
The page shows them on the node (report plain first, technical folded; attachments foldable) and
the rules in their own part; `show NAME:ID [--full]` prints the same for an agent. Text files are
edited in place; the editor puts them where they belong and --check flags what hangs loose.

The spine has four kinds of thing; sketches are checked only lightly.

  header     title summary record archived (true: kept to be read, its paths unchecked, never extended)
  track      id title plain joint
  package    id title detail status track depends work|intent evidence risks commit record
  step       id title detail stage in kind plain|intent today after packages modules needs gives record
  decision   id title question decides before status chosen reason modules options record
  touch      target change note today after packages; new=true stage=... [branch=...] for a planned
             module; id=... title=... and no target for a module whose file name is not decided
  flow       today / proposal: arrows between steps, a>b

  detail   {pick(model.DETAILS)}      sketch = title + intent only, drawn dashed, no check looks at it
  status   {pick(model.STATUSES)}
  change   {pick(model.CHANGES)}
  in       {pick(model.STEP_IN)}      kind  {pick(model.STEP_KIND)}
  ids      lower-case letters and digits (s1, d1, sources); the box id is NAME:id (whatsapp:s1)

Commands (python -m chamberlain_dev.designmap ...). A value is the text after key=, nothing else; lists are
comma-separated and a comma inside an item is written \\, ; key= with nothing after it removes the key.
  new NAME --title T [--summary S] [--replace] [--bare]     start (or start over) a proposal
  add NAME package|step|decision|track ID key=value ... [--after ID]
  add NAME touch key=value ... [--after TARGET]
  set NAME key=value ...                                    the header
  set NAME:ID | NAME:track:ID | NAME:touch:TARGET[#2] key=value ...    (commit=HEAD records the commit)
  remove NAME:ID | NAME:track:ID | NAME:touch:TARGET[#2]    refused, naming them, while others refer to it
  flow NAME today|proposal add|remove a>b c>d
  option NAME:ID add label=.. effect=.. | remove LABEL | replace LABEL label=.. effect=..
  report NAME:ID FILE [--keep]     the end-of-work report (moves FILE in; --keep copies); also
                                   report NAME:ID --template (prints the skeleton) | --remove
  attach NAME:ID FILE [--name N] [--keep] [--replace]       FILE becomes docs/ID/N.md
  attach NAME FILE --rules --applies p3,stage:solve [--keep] [--replace]    FILE becomes rules/N.md
  remove NAME:docs/ID/FILE | NAME:rules/FILE                 take an attachment out again
  show NAME:ID [--full] | NAME:docs/ID/FILE     list NAME     apply FILE   (one command per line,
                                   same syntax; all or nothing)
  set stage:ID | support:ID title=.. plain=..               architecture.toml, comments kept
  confirm ID | --all     --check

Rules of thumb: name a file only if the code or a plan names it; every explanation names the
modules it is about; start with sketches and detail an item when work on it starts. Changing a
text field drops the entry's 'checked': it has to be checked against the code again.
"""
