"""Voice input for the viewer's chat box: status, the one-time download and transcription.

Contract: docs/contracts/05-grants.md (G-23). The speech engine is `chamberlain.dictation`'s
`DictationEngine`; the real one is imported lazily, so the viewer runs without it.
`transcribe` is the one viewer route served off the server thread (see `server.py`), because
a long transcription must not stop the report page and chat polling.
"""

import importlib
from dataclasses import asdict
from pathlib import Path
from threading import Lock
from typing import Any, cast

from chamberlain.dictation import MAX_WAV_BYTES, DictationEngine, DictationStatus
from chamberlain.schema.errors import ChamberlainError, ErrorCode

TRANSCRIBE_PATH = "/api/dictation/transcribe"
WAV_TYPES = frozenset({"audio/wav", "audio/x-wav", "audio/wave"})
UNAVAILABLE = (
    "Voice input on this computer is not available in this install. "
    "Browser speech can still be used."
)


def local_engine(data_root: Path) -> DictationEngine | None:
    """The speech engine for this data root, or None when its module is not installed."""
    try:
        module = importlib.import_module("chamberlain.dictation.engine")
    except ImportError:
        return None
    return cast(DictationEngine, module.LocalDictation(data_root))


def _unavailable() -> dict[str, Any]:
    status = DictationStatus(
        runtime=False,
        model="absent",
        progress=None,
        size_bytes=0,
        name="",
        source="",
        device=None,
        message=UNAVAILABLE,
    )
    return {**asdict(status), "available": False}


class DictationAPI:
    def __init__(self, engine: DictationEngine | None) -> None:
        self._engine = engine
        self._busy = Lock()

    def busy(self) -> bool:
        """A recording is being transcribed, or the speech model is being downloaded."""
        if self._engine is None:
            return False
        return self._busy.locked() or self._engine.status().model == "downloading"

    def status(self) -> dict[str, Any]:
        if self._engine is None:
            return _unavailable()
        return {**asdict(self._engine.status()), "available": True}

    def download(self) -> dict[str, Any]:
        if self._engine is None:
            return _unavailable()
        return {**asdict(self._engine.start_download()), "available": True}

    def transcribe(self, wav: bytes) -> dict[str, Any]:
        if self._engine is None:
            raise ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, UNAVAILABLE)
        if wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
            raise ChamberlainError(ErrorCode.REQUEST_INVALID, "That is not a WAV recording.")
        if not self._busy.acquire(blocking=False):
            raise ChamberlainError(
                ErrorCode.SOURCE_BUSY, "A recording is already being turned into text."
            )
        try:
            done = self._engine.transcribe(wav)
        finally:
            self._busy.release()
        return {"text": done.text, "device": done.device, "seconds": done.seconds}


def body_length(environ: Any) -> int:
    """The declared WAV size, refused before any of it is read."""
    try:
        length = int(environ.get("CONTENT_LENGTH") or 0)
    except ValueError:
        length = -1
    if length > MAX_WAV_BYTES:
        raise ChamberlainError(
            ErrorCode.REQUEST_TOO_LARGE, "That recording is too long. Keep it under ten minutes."
        )
    if length <= 0:
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "There was no recording to read.")
    return length
