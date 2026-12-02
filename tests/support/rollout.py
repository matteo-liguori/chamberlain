"""A synthetic Codex rollout file: the session header, then chat messages."""

import json
from collections.abc import Sequence
from pathlib import Path


def message(role: str, text: str) -> dict[str, object]:
    return {
        "type": "response_item",
        "payload": {
            "type": "message",
            "role": role,
            "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}],
        },
    }


def write_rollout(
    path: Path,
    *,
    thread: str,
    cwd: Path,
    timestamp: str,
    source: str,
    originator: str,
    thread_source: str | None = None,
    messages: Sequence[tuple[str, str]] = (),
) -> Path:
    """Write one rollout at `path`. `thread_source` is left out of the header when None."""
    meta = {
        "id": thread,
        "cwd": str(cwd),
        "timestamp": timestamp,
        "source": source,
        "originator": originator,
    }
    if thread_source is not None:
        meta["thread_source"] = thread_source
    rows = [{"type": "session_meta", "payload": meta}, *(message(*pair) for pair in messages)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
    return path
