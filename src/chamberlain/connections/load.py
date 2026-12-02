"""Reading, validating and writing `config/connections.yaml`.

Contract: docs/contracts/09-storage.md (S-16). No module reads this at import (D-12).
A missing file is an empty profile (no sources); a malformed one is `config.invalid`
with the offending field named, never a traceback.
"""

import json
import os
import shutil
import tempfile
from codecs import BOM_UTF8
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import ValidationError
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from chamberlain.connections.model import Connections
from chamberlain.dataroot import refuse_inside_checkout
from chamberlain.schema.errors import ChamberlainError, ErrorCode

CONFIG_DIR = "config"
CONFIG_FILE = "connections.yaml"


def profile_path(data_root: Path) -> Path:
    return data_root / CONFIG_DIR / CONFIG_FILE


def _invalid(message: str, field: str | None = None, detail: str = "") -> ChamberlainError:
    return ChamberlainError(
        ErrorCode.CONFIG_INVALID,
        message,
        field=field,
        fix=f"Correct {CONFIG_DIR}/{CONFIG_FILE} and run `chamberlain config validate`.",
        detail=detail,
    )


def parse_connections(raw: object) -> Connections:
    """Validate an already-parsed document."""
    try:
        connections = Connections.model_validate(raw if raw is not None else {})
    except ValidationError as error:
        first = error.errors()[0]
        field = ".".join(str(part) for part in first["loc"]) or None
        # Pydantic echoes the offending input; keep it out of the message (it may be a secret).
        raise _invalid(
            f"The connection profile is not valid: {first['msg']}", field=field
        ) from None
    try:
        ZoneInfo(connections.timezone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise _invalid("The time zone is not known.", field="timezone") from None
    return connections


def load_connections(data_root: Path) -> Connections:
    """The profile under a data root. Missing file: no sources."""
    refuse_inside_checkout(data_root)
    path = profile_path(data_root)
    if not path.is_file():
        return Connections()
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise _invalid("The connection profile cannot be read.", detail=str(error)[:300]) from None
    return _parse_profile(text)


def _parse_profile(text: str) -> Connections:
    try:
        raw: Any = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise _invalid("The connection profile cannot be read.", detail=str(error)[:300]) from None
    if raw is not None and not isinstance(raw, dict):
        raise _invalid("The connection profile must be a mapping.")
    return parse_connections(raw)  # pyright: ignore[reportUnknownArgumentType]


def _member(mapping: MappingNode, name: str) -> MappingNode | None:
    for key, value in reversed(mapping.value):
        if isinstance(key, ScalarNode) and key.value == name:
            if not isinstance(value, MappingNode):
                raise _invalid(f"The {name} section must be a mapping.", field=name)
            return value
    return None


def _insert_calendar(text: str, source: str) -> str:
    """Use YAML node positions to insert a mapping entry and preserve surrounding text."""
    top = yaml.compose(text, Loader=yaml.SafeLoader)  # pyright: ignore[reportUnknownMemberType]
    if not isinstance(top, MappingNode):
        raise _invalid("The connection profile must be a mapping.")
    keys = [json.dumps(source)]
    live = _member(top, "live_test")
    if live is None:
        keys[:0] = ["live_test", "calendars"]
        target = top
    else:
        calendars = _member(live, "calendars")
        if calendars is None:
            keys.insert(0, "calendars")
        target = live if calendars is None else calendars

    if target.flow_style:
        start = text.index("{", target.start_mark.index, target.end_mark.index) + 1
        entry = "{}"
        for key in reversed(keys):
            entry = f"{{{key}: {entry}}}"
        insert = entry[1:-1] + (", " if target.value else "")
    else:
        mark = target.value[0][0].start_mark
        start = mark.index - mark.column
        if text[start : mark.index].strip():
            raise _invalid("The calendar could not be added to this YAML layout.")
        newline = "\r\n" if "\r\n" in text else "\n"
        lines = [" " * (mark.column + depth * 2) + key + ":" for depth, key in enumerate(keys)]
        lines[-1] += " {}"
        insert = newline.join(lines) + newline
    return text[:start] + insert + text[start:]


def _with_setting(text: str, section: str, name: str, value: str) -> str:
    """Set `section.name` by node position, so the owner's comments and layout stay."""
    top = yaml.compose(text, Loader=yaml.SafeLoader)  # pyright: ignore[reportUnknownMemberType]
    newline = "\r\n" if "\r\n" in text else "\n"
    if top is None:
        return f"version: 1{newline}{section}:{newline}  {name}: {value}{newline}"
    if not isinstance(top, MappingNode):
        raise _invalid("The connection profile must be a mapping.")
    found = _member(top, section)
    if found is None:
        gap = "" if text.endswith(("\n", "\r")) or not text else newline
        return f"{text}{gap}{section}:{newline}  {name}: {value}{newline}"
    for key, node in reversed(found.value):
        if isinstance(key, ScalarNode) and key.value == name:
            return text[: node.start_mark.index] + value + text[node.end_mark.index :]
    unsupported = f"The {name} could not be set in this YAML layout."
    if found.flow_style:
        start = text.index("{", found.start_mark.index, found.end_mark.index) + 1
        return text[:start] + f"{name}: {value}" + (", " if found.value else "") + text[start:]
    if not found.value:
        raise _invalid(unsupported)
    mark = found.value[0][0].start_mark
    start = mark.index - mark.column
    if text[start : mark.index].strip():
        raise _invalid(unsupported)
    return text[:start] + " " * mark.column + f"{name}: {value}" + newline + text[start:]


def _replace_profile(
    path: Path, before: bytes, changed: str, *, keep_backup: bool = True
) -> Path | None:
    """Swap in the edited text, keeping the old bytes beside it unless `keep_backup` is off.
    Return that backup, if any.

    `before` is what the edit was made from: the swap is refused if the file no longer holds
    exactly that, so a concurrent change is never overwritten.
    """
    bom = BOM_UTF8 if before.startswith(BOM_UTF8) else b""
    backup: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as staging:
            pending = Path(staging) / path.name
            pending.write_bytes(bom + changed.encode("utf-8"))
            if before:
                shutil.copymode(path, pending)
            if before and keep_backup:
                with tempfile.NamedTemporaryFile(
                    dir=path.parent, prefix=f"{path.name}.bak-", delete=False
                ) as saved:
                    saved.write(before)
                backup = Path(saved.name)
            if (path.read_bytes() if path.is_file() else b"") != before:
                raise _invalid("The connection profile changed while it was being edited.")
            os.replace(pending, path)
    except OSError as error:
        raise _invalid(
            "The connection profile could not be updated.", detail=str(error)[:300]
        ) from None
    return backup


def _read_bytes(path: Path, *, missing_ok: bool) -> tuple[bytes, str]:
    """The profile's exact bytes and its text, or `config.invalid` when it cannot be read."""
    try:
        before = path.read_bytes() if path.is_file() or not missing_ok else b""
        return before, before.decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise _invalid("The connection profile cannot be read.", detail=str(error)[:300]) from None


def set_agent(data_root: Path, agent: str) -> Path | None:
    """Choose `tick.agent` in the profile. Return the backup of the old file after a change."""
    refuse_inside_checkout(data_root)
    path = profile_path(data_root)
    before, text = _read_bytes(path, missing_ok=True)
    current = _parse_profile(text)
    if current.tick.agent == agent:
        return None
    changed = _with_setting(text, "tick", "agent", agent)
    expected = to_document(current)
    expected.setdefault("tick", {})["agent"] = agent
    if _parse_profile(changed) != parse_connections(expected):
        raise _invalid("Setting the agent would also change other settings.")
    return _replace_profile(path, before, changed) or path


VIEWER_PREFERENCES = ("voice", "theme")
"""The only `viewer:` settings the viewer page may change; the others are the owner's to edit."""


def set_viewer_preferences(data_root: Path, choices: Mapping[str, str]) -> Path | None:
    """Choose `viewer.voice` and `viewer.theme`: the one write path for what the viewer remembers
    for the owner. All the choices are checked before any is written; a name or value the model
    refuses is `config.invalid` and the file stays as it was. Return the profile's path after a
    change. No backup is kept: a theme toggle should not leave a file behind each time."""
    refuse_inside_checkout(data_root)
    unknown = sorted(set(choices) - set(VIEWER_PREFERENCES))
    if unknown:
        raise _invalid(f"{unknown[0]} is not a viewer preference.", field=f"viewer.{unknown[0]}")
    path = profile_path(data_root)
    before, text = _read_bytes(path, missing_ok=True)
    current = _parse_profile(text)
    expected = to_document(current)
    expected.setdefault("viewer", {}).update(choices)
    wanted = parse_connections(expected)
    changed = text
    for name, value in choices.items():
        if getattr(current.viewer, name) != value:
            changed = _with_setting(changed, "viewer", name, value)
    if changed == text:
        return None
    if _parse_profile(changed) != wanted:
        raise _invalid("Setting the viewer preferences would also change other settings.")
    _replace_profile(path, before, changed, keep_backup=False)
    return path


def add_test_calendar(data_root: Path, source: str) -> Path | None:
    """Enroll an existing calendar. Return the exact-byte backup path after a change."""
    refuse_inside_checkout(data_root)
    path = profile_path(data_root)
    before, text = _read_bytes(path, missing_ok=False)
    current = _parse_profile(text)
    if not source.startswith("calendar:") or source not in current.sources:
        raise _invalid("Choose a configured calendar source ID.", field="source")
    if source in current.live_test.calendars:
        return None

    changed = _insert_calendar(text, source)
    after = _parse_profile(changed)
    expected = to_document(current)
    expected["live_test"]["calendars"][source] = {}
    if after != parse_connections(expected):
        raise _invalid("Adding the test calendar would also change other settings.")

    return _replace_profile(path, before, changed)


def _last_end(node: Node) -> int:
    """Where a node's own text ends, without the blank lines and comments after it."""
    if isinstance(node, MappingNode) and node.value and not node.flow_style:
        return _last_end(node.value[-1][1])
    if isinstance(node, SequenceNode) and node.value and not node.flow_style:
        return _last_end(node.value[-1])
    return node.end_mark.index


def _with_sources(text: str, entries: dict[str, dict[str, Any]]) -> str:
    """Set source entries by node position, so the owner's comments and layout stay."""
    top = yaml.compose(text, Loader=yaml.SafeLoader)  # pyright: ignore[reportUnknownMemberType]
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = {name: f"{json.dumps(name)}: {json.dumps(entry)}" for name, entry in entries.items()}
    if top is None:
        body = "".join(f"  {line}{newline}" for line in lines.values())
        return f"version: 1{newline}sources:{newline}{body}"
    if not isinstance(top, MappingNode):
        raise _invalid("The connection profile must be a mapping.")
    sources = _member(top, "sources")
    if sources is None:
        gap = "" if text.endswith(("\n", "\r")) or not text else newline
        body = "".join(f"  {line}{newline}" for line in lines.values())
        return f"{text}{gap}sources:{newline}{body}"
    edits: list[tuple[int, int, str]] = []
    fresh: list[str] = []
    old = {key.value: value for key, value in sources.value if isinstance(key, ScalarNode)}
    for name, entry in entries.items():
        if name in old:
            edits.append((old[name].start_mark.index, _last_end(old[name]), json.dumps(entry)))
        else:
            fresh.append(lines[name])
    if fresh and sources.flow_style:
        start = text.index("{", sources.start_mark.index, sources.end_mark.index) + 1
        edits.append((start, start, ", ".join(fresh) + (", " if sources.value else "")))
    elif fresh:
        if not sources.value:
            raise _invalid("The source could not be added to this YAML layout.")
        mark = sources.value[0][0].start_mark
        start = mark.index - mark.column
        if text[start : mark.index].strip():
            raise _invalid("The source could not be added to this YAML layout.")
        pad = " " * mark.column
        edits.append((start, start, "".join(f"{pad}{line}{newline}" for line in fresh)))
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def write_sources(path: Path, entries: dict[str, dict[str, Any]]) -> bool:
    """Add or update source entries in the profile. True when the file changed.

    The owner's comments and layout stay; the old file is kept as a backup.
    """
    refuse_inside_checkout(path)
    try:
        before = path.read_bytes() if path.is_file() else b""
        text = before.decode("utf-8-sig")
        loaded: Any = yaml.safe_load(text)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise _invalid("The connection profile cannot be read.", detail=str(error)[:300]) from None
    if loaded is not None and not isinstance(loaded, dict):
        raise _invalid("The connection profile must be a mapping.")
    document = cast(dict[str, Any], loaded or {})
    found: Any = document.get("sources") or {}
    if not isinstance(found, dict):
        raise _invalid("The sources section must be a mapping.", field="sources")
    existing = cast(dict[str, Any], found)
    wanted = {name: entry for name, entry in entries.items() if existing.get(name) != entry}
    if not wanted:
        return False
    changed = _with_sources(text, wanted)
    expected = dict(document)
    expected["sources"] = {**existing, **wanted}
    if not document:
        expected["version"] = 1
    try:
        after = yaml.safe_load(changed)
    except yaml.YAMLError:
        after = None
    if after != expected:
        raise _invalid("Adding the sources would also change other settings.")
    _replace_profile(path, before, changed)
    return True


def to_document(connections: Connections) -> dict[str, Any]:
    """The plain-data form that is written to disk and shown by `config show` (no secret)."""
    return connections.model_dump(mode="json", exclude_none=True)


def dump_connections(connections: Connections) -> str:
    return yaml.safe_dump(  # pyright: ignore[reportUnknownMemberType]
        to_document(connections), sort_keys=True, allow_unicode=True
    )


def atomic_write(path: Path, text: str, *, newline: str | None = None) -> None:
    """Write `text` beside `path`, then rename it into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
    pending.write_text(text, encoding="utf-8", newline=newline)
    os.replace(pending, path)


def save_connections(data_root: Path, connections: Connections) -> bool:
    """Write the profile atomically. False when the file already holds exactly this text."""
    path = profile_path(data_root)
    text = dump_connections(connections)
    if path.is_file() and path.read_text(encoding="utf-8-sig") == text:
        return False
    atomic_write(path, text)
    return True
