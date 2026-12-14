# pyright: basic
"""Is a hand-written explanation older than the code it is about?

Each stage, group, step, package and decision may carry ``checked = "<commit>"``: the newest
commit that touched its modules when somebody last read the text against the code. At build
time, if a newer commit has touched those modules, the explanation is marked on the page
("code changed since this was written") and listed in the Checks panel. The ``confirm``
command (``python -m chamberlain_dev.designmap confirm``) writes the current commit after re-reading.
Without git the check is skipped and the page says so.
"""

import subprocess
from pathlib import Path

from chamberlain_dev.designmap import checks


def git(root, *args):
    """Output of one git command in ``root``; ``None`` when git is missing or the command fails."""
    try:
        run = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return run.stdout if run.returncode == 0 else None


def newest_commit(root, paths):
    """Short hash of the newest commit touching ``paths`` (``""`` when none)."""
    out = git(root, "log", "-1", "--format=%h", "--", *paths)
    return (out or "").strip()


def annotate(data, root):
    """Set ``stale`` on every explanation whose code changed after its ``checked`` commit.

    Returns the findings for the Checks panel; records on ``data["meta"]`` whether the
    check ran."""
    root = Path(root)
    if git(root, "rev-parse", "--git-dir") is None:
        data["meta"]["freshness"] = "skipped"
        return []
    data["meta"]["freshness"] = "checked"
    out, unconfirmed = [], []
    archived = {prop["id"] for prop in data["proposals"] if prop["archived"]}  # never checked
    for prop in data["proposals"]:  # a recorded commit must exist
        for package in prop["packages"] if prop["id"] not in archived else []:
            if (
                package["commit"]
                and git(root, "cat-file", "-e", f"{package['commit']}^{{commit}}") is None
            ):
                out.append(
                    {
                        "proposal": prop["id"],
                        "kind": "gitcommit",
                        "text": f"Package {package['local']} records commit {package['commit']}, "
                        "which is not in this repository.",
                        "ref": package["id"],
                    }
                )
    for box, (entry, paths, _named) in checks.anchors(data).items():
        if not paths or entry.get("detail") == "sketch":
            continue
        proposal = box.split(":")[0] if not box.startswith(("stage:", "support:")) else ""
        if proposal in archived:
            continue
        if not entry["checked"]:
            unconfirmed.append(box)
            continue
        later = git(root, "log", "--format=%h%x09%cs", f"{entry['checked']}..HEAD", "--", *paths)
        if later is None:
            entry["stale"] = {
                "commit": "",
                "date": "",
                "why": "its checked commit is unknown to git",
            }
        elif later.strip():
            commit, date = later.splitlines()[0].split("\t")
            entry["stale"] = {"commit": commit, "date": date, "why": ""}
        else:
            continue
        stale = entry["stale"]
        since = f"commit {stale['commit']} on {stale['date']}" if stale["commit"] else stale["why"]
        out.append(
            {
                "proposal": proposal,
                "kind": "stale",
                "text": f"'{entry['title']}': code changed since this was written ({since}). "
                f"Re-read it, then run: python -m chamberlain_dev.designmap confirm {box}",
                "ref": box,
            }
        )
    if unconfirmed:
        out.append(
            {
                "proposal": "",
                "kind": "unconfirmed",
                "text": f"{len(unconfirmed)} explanations have never been checked against the code "
                "(no 'checked' commit). After re-reading them, run: "
                "python -m chamberlain_dev.designmap confirm --all",
                "ref": unconfirmed[0],
            }
        )
    return out
