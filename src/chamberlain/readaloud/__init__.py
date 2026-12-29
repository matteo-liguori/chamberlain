"""Read aloud for the viewer: the shared interface between the viewer and a voice.

The viewer sends a few sentences of the report at a time (a page at a time to an external
voice) and gets back a WAV to play. The voice
runs on this computer, built in (`engine.py`) or the owner's own tool (`server.py`); nothing here
sends text or audio anywhere else.
"""

from dataclasses import dataclass
from typing import Literal, Protocol

from chamberlain.schema.errors import ChamberlainError, ErrorCode

VoiceState = Literal["absent", "downloading", "ready", "failed"]

MAX_CHARS = 1000
"""Longest passage the built-in voice speaks in one request. The page sends less; the report is
read in pieces."""
EXTERNAL_MAX_CHARS = 3000
"""Longest passage an external voice is sent in one request: a big voice is quicker per word on
long text. The page sends about half; if the built-in voice stands in, it reads it line by line."""
SPEEDS = {"slow": 0.85, "normal": 1.0, "fast": 1.2}
"""The owner's reading speeds (`viewer.reading_speed`)."""


@dataclass(frozen=True)
class ReadAloudStatus:
    runtime: bool
    """The optional voice runtime (`chamberlain[read-aloud]`) is installed."""
    model: VoiceState
    progress: float | None
    """0.0 to 1.0 while downloading, otherwise None."""
    size_bytes: int
    """Download size, shown to the owner before they agree to it."""
    name: str
    source: str
    message: str | None
    """A plain sentence for the owner when something needs doing or went wrong."""


def too_long() -> ChamberlainError:
    return ChamberlainError(
        ErrorCode.REQUEST_TOO_LARGE, "That passage is too long to read in one piece."
    )


class Speaker(Protocol):
    def speak(self, text: str, speed: float) -> bytes:
        """A WAV of `text`. Raises ChamberlainError for owner-facing failures (no runtime,
        voice not ready or not answering, nothing or too much to say)."""
        ...


class ReadAloudEngine(Speaker, Protocol):
    """The built-in voice, which Chamberlain also downloads."""

    def status(self) -> ReadAloudStatus: ...

    def start_download(self) -> ReadAloudStatus:
        """Start the one-time voice download in the background; idempotent."""
        ...
