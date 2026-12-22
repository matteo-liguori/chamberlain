"""Read aloud on the report: status, the one-time voice download and speaking a passage.

The built-in voice is `chamberlain.readaloud`'s `ReadAloudEngine`; its runtime is optional and
loaded only when first used. The owner may name a speech server of their own on this computer
instead (`viewer.read_aloud_server`); when it fails, the built-in voice reads the passage. The
page sends the text it is showing, so speaking never touches the store and is served off the
server thread, like a transcription (see `server.py`).
"""

import base64
import io
import wave
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from chamberlain.connections.load import load_connections
from chamberlain.readaloud import (
    EXTERNAL_MAX_CHARS,
    SPEEDS,
    ReadAloudEngine,
    ReadAloudStatus,
    Speaker,
)
from chamberlain.readaloud.engine import LocalReadAloud
from chamberlain.readaloud.server import ServerReadAloud
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.viewer.routes import Request

SPEAK_PATH = "/api/read-aloud/speak"
UNAVAILABLE = "Read aloud is not available in this install."


def local_voice(
    data_root: Path, wrap: Callable[[Callable[[], None]], Callable[[], None]]
) -> ReadAloudEngine:
    return LocalReadAloud(data_root, wrap=wrap)


def external_voice(data_root: Path) -> Callable[[], Speaker | None]:
    """The owner's own speech server as the profile names it now; None when it names none."""

    def named() -> Speaker | None:
        viewer = load_connections(data_root).viewer
        if viewer.read_aloud_server is None:
            return None
        return ServerReadAloud(
            viewer.read_aloud_server, viewer.read_aloud_model, viewer.read_aloud_voice
        )

    return named


def _reply(status: ReadAloudStatus, available: bool = True) -> dict[str, Any]:
    return {**asdict(status), "available": available}


def _unavailable() -> dict[str, Any]:
    status = ReadAloudStatus(False, "absent", None, 0, "", "", UNAVAILABLE)
    return _reply(status, available=False)


class ReadAloudAPI:
    def __init__(
        self,
        engine: ReadAloudEngine | None,
        external: Callable[[], Speaker | None] = lambda: None,
    ) -> None:
        self._engine = engine
        self._external = external

    def status(self, request: Request) -> dict[str, Any]:
        return _unavailable() if self._engine is None else _reply(self._engine.status())

    def download(self, request: Request) -> dict[str, Any]:
        return _unavailable() if self._engine is None else _reply(self._engine.start_download())

    def speak(self, request: Request) -> dict[str, Any]:
        """`POST /api/read-aloud/speak` (`{"text": ..., "speed": "slow", "voice": "server"}`): a
        WAV, base64, with a `notice` when the built-in voice stood in for the external one."""
        if self._engine is None:
            raise ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, UNAVAILABLE)
        text = request.json.get("text")
        speed = request.json.get("speed", "normal")
        voice = request.json.get("voice", "cori")
        if not isinstance(text, str) or speed not in SPEEDS or voice not in ("cori", "server"):
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID, "Send text, a reading speed and a voice."
            )
        if voice == "cori":
            return _audio(self._engine.speak(text, SPEEDS[speed]))
        if len(text) > EXTERNAL_MAX_CHARS:
            raise ChamberlainError(
                ErrorCode.REQUEST_TOO_LARGE, "That passage is too long to read in one piece."
            )
        try:
            external = self._external()
            if external is not None:
                return _audio(external.speak(text, SPEEDS[speed]))
        except ChamberlainError as failure:
            try:
                wav = _by_line(self._engine, text, SPEEDS[speed])
            except ChamberlainError:
                raise failure from None
            notice = f"{failure.message.rstrip('.')}; Cori is reading instead."
            return {**_audio(wav), "notice": notice}
        return _audio(_by_line(self._engine, text, SPEEDS[speed]))  # no server named any more


def _by_line(engine: ReadAloudEngine, text: str, speed: float) -> bytes:
    """The built-in voice reads a passage of lines (the page sends one per paragraph piece) one
    at a time, each within its own limit, and the sound is joined."""
    wavs = [engine.speak(line, speed) for line in text.splitlines() if line.strip()]
    if len(wavs) <= 1:
        return wavs[0] if wavs else engine.speak(text, speed)
    out = io.BytesIO()
    with wave.open(out, "wb") as writer:
        for number, wav in enumerate(wavs):
            with wave.open(io.BytesIO(wav)) as part:
                if number == 0:
                    writer.setparams(part.getparams())
                writer.writeframes(part.readframes(part.getnframes()))
    return out.getvalue()


def _audio(wav: bytes) -> dict[str, Any]:
    return {"audio": base64.b64encode(wav).decode("ascii")}
