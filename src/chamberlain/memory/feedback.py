"""Bug reports and feature requests about Chamberlain itself (`keep` kind `request`): one private
Markdown file each in the data root. Nothing here sends anything: the owner may submit one from the
viewer (`surface/viewer/requests_api.py`), or the developer package reads them."""

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

from chamberlain import __version__
from chamberlain.domain.timefmt import ts
from chamberlain.ports.clock import Clock
from chamberlain.schema.errors import ChamberlainError, ErrorCode

REQUESTS_DIR = "requests"
DONE_DIR = "done"
_ID = re.compile(r"[a-z0-9-]+")


@dataclass(frozen=True)
class Entry:
    date: str
    id: str
    title: str
    text: str
    path: Path


def _file_id(title: str) -> str:
    """Safe whatever the title holds. The hash keeps titles with the same plain letters apart."""
    words = title.casefold()
    slug = re.sub(r"[^a-z0-9]+", "-", words)[:48].strip("-") or "request"
    return f"{slug}-{hashlib.sha256(words.encode()).hexdigest()[:6]}"


def save(
    data_root: Path, clock: Clock, *, title: str, text: str, session: str | None
) -> tuple[str, bool]:
    """Write a new request, or add to the open one of the same title. Returns its path relative
    to the data root and whether it was an addition."""
    title = " ".join(title.split())
    name = f"{_file_id(title)}.md"
    path = data_root / REQUESTS_DIR / name
    now = ts(clock.now())
    entry = f"- date: {now}\n- session: {session}\n- version: {__version__}\n\n{text.rstrip()}\n"
    added = path.exists()
    body = (
        f"{path.read_text(encoding='utf-8')}\n## Added {now}\n\n{entry}"
        if added
        else f"# {title}\n\n{entry}"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".tmp")
    pending.write_text(body, encoding="utf-8", newline="\n")
    os.replace(pending, path)
    return f"{REQUESTS_DIR}/{name}", added


def open_requests(data_root: Path) -> list[Entry]:
    """The requests not yet done, oldest first."""
    found: list[Entry] = []
    for path in (data_root / REQUESTS_DIR).glob("*.md"):
        title, _, text = path.read_text(encoding="utf-8").partition("\n")
        date = next(
            (
                n.removeprefix("- date: ")[:10]
                for n in text.splitlines()
                if n.startswith("- date: ")
            ),
            "",
        )
        found.append(Entry(date, path.stem, title.removeprefix("# "), text.strip(), path))
    return sorted(found, key=lambda e: (e.date, e.id))


def locate(data_root: Path, ident: str, *, only_open: bool = False) -> Path:
    folder = data_root / REQUESTS_DIR
    if _ID.fullmatch(ident):
        for place in (folder,) if only_open else (folder, folder / DONE_DIR):
            path = place / f"{ident}.md"
            if path.is_file():
                return path
    raise ChamberlainError(
        ErrorCode.REQUEST_UNKNOWN_HANDLE,
        "No open request has that id." if only_open else "No request has that id.",
        fix="The id is the second column of `requests`.",
    )


def finish(data_root: Path, ident: str) -> Path:
    """Move an open request to `done`, never over an earlier one of the same name."""
    source = locate(data_root, ident, only_open=True)
    done = source.parent / DONE_DIR
    done.mkdir(exist_ok=True)
    target = done / source.name
    number = 1
    while target.exists():
        number += 1
        target = done / f"{ident}-{number}.md"
    os.replace(source, target)
    return target
