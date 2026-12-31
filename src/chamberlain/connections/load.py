"""Reading, validating and writing `config/connections.yaml`.

No module reads this at import (D-12).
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
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import ValidationError
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from chamberlain.connections.model import Connections
from chamberlain.dataroot import refuse_inside_checkout
from chamberlain.schema.errors import ChamberlainError, ErrorCode

CONFIG_DIR = "config"
CONFIG_FILE = "connections.yaml"


BRIDGE_DIR_NAME = "bridge"
UNREADABLE = "The connection profile cannot be read."


def bridge_directory(connections: Connections, data_root: Path) -> Path:
    return Path(connections.bridge_dir) if connections.bridge_dir else data_root / BRIDGE_DIR_NAME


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


def _unreadable(error: Exception) -> ChamberlainError:
    return _invalid(UNREADABLE, detail=str(error)[:300])


def _not_a_mapping() -> ChamberlainError:
    return _invalid("The connection profile must be a mapping.")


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
        raise _unreadable(error) from None
    return _parse_profile(text)


def _parse_profile(text: str) -> Connections:
    try:
        raw: Any = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise _unreadable(error) from None
    if raw is not None and not isinstance(raw, dict):
        raise _not_a_mapping()
    return parse_connections(raw)  # pyright: ignore[reportUnknownArgumentType]


def yaml_member(mapping: MappingNode, name: str) -> MappingNode | None:
    for key, value in reversed(mapping.value):
        if isinstance(key, ScalarNode) and key.value == name:
            if not isinstance(value, MappingNode):
                raise _invalid(f"The {name} section must be a mapping.", field=name)
            return value
    return None


def _last_end(node: Node) -> int:
    """Where a node's own text ends, without the blank lines and comments after it."""
    if isinstance(node, MappingNode) and node.value and not node.flow_style:
        return _last_end(node.value[-1][1])
    if isinstance(node, SequenceNode) and node.value and not node.flow_style:
        return _last_end(node.value[-1])
    return node.end_mark.index


def _with_entries(text: str, section: str, entries: Mapping[str, str], refused: str) -> str:
    """Set entries (name to YAML value) of a section by node position, so the owner's comments
    and layout stay. `refused` is said of a layout with no safe place for a new one."""
    top = yaml.compose(text, Loader=yaml.SafeLoader)  # pyright: ignore[reportUnknownMemberType]
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = {
        name: f"{name if name.isidentifier() else json.dumps(name)}: {value}"
        for name, value in entries.items()
    }
    whole = f"{section}:{newline}" + "".join(f"  {line}{newline}" for line in lines.values())
    if top is None:
        return f"version: 1{newline}{whole}"
    if not isinstance(top, MappingNode):
        raise _not_a_mapping()
    found = yaml_member(top, section)
    if found is None:
        gap = "" if text.endswith(("\n", "\r")) or not text else newline
        return f"{text}{gap}{whole}"
    old = {key.value: value for key, value in found.value if isinstance(key, ScalarNode)}
    edits = [
        (old[name].start_mark.index, _last_end(old[name]), value)
        for name, value in entries.items()
        if name in old
    ]
    fresh = [line for name, line in lines.items() if name not in old]
    if fresh and found.flow_style:
        start = text.index("{", found.start_mark.index, found.end_mark.index) + 1
        edits.append((start, start, ", ".join(fresh) + (", " if found.value else "")))
    elif fresh:
        if not found.value:
            raise _invalid(refused)
        mark = found.value[0][0].start_mark
        start = mark.index - mark.column
        if text[start : mark.index].strip():
            raise _invalid(refused)
        pad = " " * mark.column
        edits.append((start, start, "".join(f"{pad}{line}{newline}" for line in fresh)))
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def replace_profile(path: Path, before: bytes, changed: str) -> None:
    """Swap in the edited text.

    `before` is what the edit was made from: the swap is refused if the file no longer holds
    exactly that, so a concurrent change is never overwritten.
    """
    bom = BOM_UTF8 if before.startswith(BOM_UTF8) else b""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as staging:
            pending = Path(staging) / path.name
            pending.write_bytes(bom + changed.encode("utf-8"))
            if before:
                shutil.copymode(path, pending)
            if (path.read_bytes() if path.is_file() else b"") != before:
                raise _invalid("The connection profile changed while it was being edited.")
            os.replace(pending, path)
    except OSError as error:
        raise _invalid(
            "The connection profile could not be updated.", detail=str(error)[:300]
        ) from None


def read_profile_bytes(path: Path, *, missing_ok: bool) -> tuple[bytes, str]:
    """The profile's exact bytes and its text, or `config.invalid` when it cannot be read."""
    try:
        before = path.read_bytes() if path.is_file() or not missing_ok else b""
        return before, before.decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise _unreadable(error) from None


def _set(data_root: Path, section: str, choices: Mapping[str, str]) -> Path | None:
    """Set values in one section of the profile and nothing else. All are checked before any is
    written; a value the model refuses is `config.invalid` and the file stays as it was. The
    profile's path after a change."""
    refuse_inside_checkout(data_root)
    path = profile_path(data_root)
    before, text = read_profile_bytes(path, missing_ok=True)
    document = to_document(_parse_profile(text))
    now = document.setdefault(section, {})
    changes = {name: value for name, value in choices.items() if now.get(name) != value}
    now.update(changes)
    wanted = parse_connections(document)
    if not changes:
        return None
    named = " and ".join(changes)
    changed = _with_entries(
        text, section, changes, f"The {named} could not be set in this YAML layout."
    )
    if _parse_profile(changed) != wanted:
        raise _invalid(f"Setting the {named} would also change other settings.")
    replace_profile(path, before, changed)
    return path


def set_agent(data_root: Path, agent: str) -> bool:
    """Choose `tick.agent` in the profile. True when the file changed."""
    return _set(data_root, "tick", {"agent": agent}) is not None


VIEWER_PREFERENCES = ("voice", "theme", "reading_speed", "read_aloud")
"""The only `viewer:` settings the viewer page may change; the others are the owner's to edit."""


def set_viewer_preferences(data_root: Path, choices: Mapping[str, str]) -> Path | None:
    """Choose among `VIEWER_PREFERENCES`: the one write path for what the viewer remembers
    for the owner. Return the profile's path after a change."""
    unknown = sorted(set(choices) - set(VIEWER_PREFERENCES))
    if unknown:
        raise _invalid(f"{unknown[0]} is not a viewer preference.", field=f"viewer.{unknown[0]}")
    return _set(data_root, "viewer", choices)


def add_sources(data_root: Path, entries: dict[str, dict[str, Any]]) -> bool:
    """`write_sources` on the profile under `data_root`; what a connector's setup is given."""
    return write_sources(profile_path(data_root), entries)


def write_sources(path: Path, entries: dict[str, dict[str, Any]]) -> bool:
    """Add or update source entries in the profile. True when the file changed.

    The owner's comments and layout stay.
    """
    refuse_inside_checkout(path)
    before, text = read_profile_bytes(path, missing_ok=True)
    try:
        loaded: Any = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise _unreadable(error) from None
    if loaded is not None and not isinstance(loaded, dict):
        raise _not_a_mapping()
    document = cast(dict[str, Any], loaded or {})
    found: Any = document.get("sources") or {}
    if not isinstance(found, dict):
        raise _invalid("The sources section must be a mapping.", field="sources")
    existing = cast(dict[str, Any], found)
    wanted = {name: entry for name, entry in entries.items() if existing.get(name) != entry}
    if not wanted:
        return False
    changed = _with_entries(
        text,
        "sources",
        {name: json.dumps(entry) for name, entry in wanted.items()},
        "The source could not be added to this YAML layout.",
    )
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
    replace_profile(path, before, changed)
    return True


def to_document(connections: Connections) -> dict[str, Any]:
    """The plain-data form that is written to disk and shown by `config show` (no secret)."""
    return connections.model_dump(mode="json", exclude_none=True)


def dump_connections(connections: Connections) -> str:
    return yaml.safe_dump(  # pyright: ignore[reportUnknownMemberType]
        to_document(connections), sort_keys=True, allow_unicode=True
    )
