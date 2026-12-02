"""Which code a process started with, and whether it has been updated since.

Contract: docs/contracts/07-attention.md (A-40, A-41). A long-running process (an agent app's MCP
tool server, the viewer) keeps the code it imported at start. After an update it would run the old
rules, for example an old storage sweep quarantining a folder the new code knows about. The
fingerprint is the checkout's Git HEAD, read from the `.git` files, or the package version and the
highest bundled migration number when the code is not a Git checkout. This is the one place that
logic lives.
"""

import logging
import re
from pathlib import Path
from typing import Literal

from chamberlain import __version__
from chamberlain.agents import AgentId, agent_name
from chamberlain.dataroot import checkout_root
from chamberlain.domain.canonical import sha256_text
from chamberlain.store.migrate import latest_bundled_version

log = logging.getLogger("chamberlain.codeprint")

_SHA = re.compile(r"^[0-9a-f]{40,64}$")


def _git_dir(root: Path) -> Path:
    dot = root / ".git"
    if dot.is_file():  # a linked work tree: `gitdir: <path>`
        text = dot.read_text(encoding="utf-8").strip()
        return (root / text.removeprefix("gitdir:").strip()).resolve()
    return dot


def git_head(root: Path) -> str | None:
    """The commit the checkout is on, or None when it cannot be read just now (mid-update)."""
    try:
        git = _git_dir(root)
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if _SHA.match(head):
            return head
        ref = head.removeprefix("ref:").strip()
        common = git
        if (git / "commondir").is_file():
            common = (git / (git / "commondir").read_text(encoding="utf-8").strip()).resolve()
        for base in (git, common):
            loose = base / ref
            if loose.is_file() and _SHA.match(sha := loose.read_text(encoding="utf-8").strip()):
                return sha
        packed = common / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                sha, _, name = line.partition(" ")
                if name.strip() == ref and _SHA.match(sha):
                    return sha
    except (OSError, ValueError):
        pass
    return None


def read() -> str | None:
    """The code on disk now: `git:<HEAD>`, or `v<version>+m<migration>` outside a checkout.
    None when a checkout's HEAD cannot be read."""
    root = checkout_root()
    if root is None:
        return f"v{__version__}+m{latest_bundled_version()}"
    head = git_head(root)
    return None if head is None else f"git:{head}"


STARTED: str | None = read()
"""Read once, when the process imports this module (that is, when it starts)."""
_logged = False
CODE_HEADER = "X-Chamberlain-Code"
"""The response header that tells the page which code the viewer runs (`started_id`)."""


def started_id() -> str | None:
    """A short opaque name for the code this process started with. A page that sees it change
    knows the viewer was replaced by one on new code, and reloads its own files."""
    return None if STARTED is None else sha256_text(STARTED)[:12]


def out_of_date() -> bool:
    """True when the code on disk is not the code this process started with. A fingerprint that
    cannot be read now never counts as a change."""
    global _logged
    now = read()
    changed = now is not None and STARTED is not None and now != STARTED
    if changed and not _logged:
        _logged = True
        log.warning("the code was updated since this process started; maintenance is paused")
    return changed


def agent_restart_note(agent: AgentId) -> str | None:
    """For the agent (the MCP tool server): the app that runs the server is the one to restart."""
    if not out_of_date():
        return None
    return (
        "Chamberlain was updated since this tool server started, so it is running old code and "
        f"has paused its maintenance. Tell the owner that {agent_name(agent)} needs restarting."
    )


def viewer_restart_note(restart: Literal["waiting", "failed"] | None = None) -> str | None:
    """For the owner, in the viewer: the viewer is the process that is out of date. `restart` is
    what a viewer that restarts itself is doing (`surface/viewer/restart.py`): waiting for its
    current work to finish, or unable to load the new code. None: it cannot restart itself."""
    if not out_of_date():
        return None
    if restart == "waiting":
        return (
            "Chamberlain was updated after the viewer started. The viewer will restart itself "
            "once the work it is doing has finished."
        )
    if restart == "failed":
        return (
            "Chamberlain was updated, but the new code could not be loaded, so the old viewer is "
            "still running. Close the viewer and start it again (`chamberlain viewer`) once the "
            "update is fixed."
        )
    return (
        "Chamberlain was updated after the viewer started, so the viewer is showing old code. "
        "Close the viewer and start it again (`chamberlain viewer`)."
    )
