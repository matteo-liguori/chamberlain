# pyright: basic
"""``python -m chamberlain_dev.designmap confirm ID...`` writes the current commit as ``checked``.

Re-read the explanation against the code first: this only records that you did."""

from pathlib import Path

from chamberlain_dev.designmap import checks, freshness, model, tomledit


def set_checked(text, wanted):
    """``text`` with ``checked`` set for every ``(table, local id)`` in ``wanted`` (a dict to
    the commit); returns the new text and the set of entries that were found."""
    return tomledit.edit(text, {key: {"checked": commit} for key, commit in wanted.items()})


def run(ids, everything=False, root=None, architecture=None, proposals=None):
    """Confirm ``ids`` (or every explanation); return ``{box id: commit}``."""
    root = Path(root) if root else model.ROOT
    architecture = Path(architecture) if architecture else model.ARCHITECTURE
    proposals = Path(proposals) if proposals else model.PROPOSALS
    if freshness.git(root, "rev-parse", "--git-dir") is None:
        raise model.ModelError("confirm needs git, and git is not available here")
    data = model.load(root, architecture, proposals)
    units = checks.anchors(data)
    kinds = {
        item["id"]: kind
        for prop in data["proposals"]
        for kind, key in (("step", "steps"), ("package", "packages"), ("decision", "decisions"))
        for item in prop[key]
    }
    archived = {prop["id"] for prop in data["proposals"] if prop["archived"]}
    chosen = list(units) if everything else list(ids)
    done, plan = {}, {}
    for box in chosen:
        if box not in units:
            raise model.ModelError(
                f"'{box}' is not a hand-written explanation (see the ids on the page)"
            )
        if box.partition(":")[0] in archived:  # an archived plan is never edited
            if everything:
                continue
            raise model.ModelError(f"'{box}' belongs to an archived proposal: it is not confirmed")
        _entry, paths, _named = units[box]
        if not paths:
            if everything:
                continue
            raise model.ModelError(
                f"'{box}' names no module, so there is nothing to confirm it against"
            )
        commit = freshness.newest_commit(root, paths)
        if not commit:
            continue
        done[box] = commit
        owner, _, local = box.partition(":")
        if owner in ("stage", "support"):
            plan.setdefault(architecture, {})[(owner, local)] = commit
        else:
            plan.setdefault(model.plan_file(proposals, owner), {})[(kinds[box], local)] = commit
    for path, wanted in plan.items():
        text = path.read_text(encoding="utf-8")
        new, found = set_checked(text, wanted)
        missing = set(wanted) - found
        if missing:
            raise model.ModelError(f"{path.name}: no entry found for {sorted(missing)}")
        path.write_text(new, encoding="utf-8", newline="")
    return done
