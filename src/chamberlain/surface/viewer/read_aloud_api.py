"""Read aloud on the report: status, the one-time voice download and speaking a passage.

The voice is `chamberlain.readaloud`'s `ReadAloudEngine`; its runtime is optional and loaded
only when first used. The page sends the text it is showing, so speaking never touches the
store and is served off the server thread, like a transcription (see `server.py`).
"""

import base64
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from chamberlain.readaloud import SPEEDS, ReadAloudEngine, ReadAloudStatus
from chamberlain.readaloud.engine import LocalReadAloud
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.viewer.routes import Request

SPEAK_PATH = "/api/read-aloud/speak"
UNAVAILABLE = "Read aloud is not available in this install."


def local_voice(
    data_root: Path, wrap: Callable[[Callable[[], None]], Callable[[], None]]
) -> ReadAloudEngine:
    return LocalReadAloud(data_root, wrap=wrap)


def _reply(status: ReadAloudStatus, available: bool = True) -> dict[str, Any]:
    return {**asdict(status), "available": available}


def _unavailable() -> dict[str, Any]:
    status = ReadAloudStatus(False, "absent", None, 0, "", "", UNAVAILABLE)
    return _reply(status, available=False)


class ReadAloudAPI:
    def __init__(self, engine: ReadAloudEngine | None) -> None:
        self._engine = engine

    def status(self, request: Request) -> dict[str, Any]:
        return _unavailable() if self._engine is None else _reply(self._engine.status())

    def download(self, request: Request) -> dict[str, Any]:
        return _unavailable() if self._engine is None else _reply(self._engine.start_download())

    def speak(self, request: Request) -> dict[str, Any]:
        """`POST /api/read-aloud/speak` (`{"text": ..., "speed": "slow"}`): a WAV, base64."""
        if self._engine is None:
            raise ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, UNAVAILABLE)
        text = request.json.get("text")
        speed = request.json.get("speed", "normal")
        if not isinstance(text, str) or speed not in SPEEDS:
            raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Send text and a reading speed.")
        wav = self._engine.speak(text, SPEEDS[speed])
        return {"audio": base64.b64encode(wav).decode("ascii")}
