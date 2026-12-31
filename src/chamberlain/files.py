"""Writing a file whole: a reader sees the old text or the new, never half of it."""

import contextlib
from pathlib import Path
from uuid import uuid4


def atomic_write(
    path: Path, text: str, *, newline: str | None = None, private: bool = False
) -> None:
    """Write `text` beside `path`, then rename it into place. `private`: only this user reads it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
    try:
        pending.write_text(text, encoding="utf-8", newline=newline)
        if private:
            with contextlib.suppress(OSError):
                pending.chmod(0o600)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)
