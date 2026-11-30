"""Voice input for the viewer: the shared interface between the viewer and a speech engine.

The viewer records speech and sends 16 kHz mono 16-bit PCM WAV. An engine turns it into
text on this computer. Nothing here sends audio anywhere else; the browser's own online
speech recognition is chosen and run entirely in the viewer page.
"""

from dataclasses import dataclass
from typing import Literal, Protocol

ModelState = Literal["absent", "downloading", "ready", "failed"]
Device = Literal["gpu", "cpu"]

SAMPLE_RATE = 16_000
MAX_SECONDS = 600
"""Longest recording accepted, so the WAV body stays under `MAX_WAV_BYTES`."""
MAX_WAV_BYTES = 44 + MAX_SECONDS * SAMPLE_RATE * 2


@dataclass(frozen=True)
class DictationStatus:
    runtime: bool
    """The optional speech runtime (`chamberlain[dictation]`) is installed."""
    model: ModelState
    progress: float | None
    """0.0 to 1.0 while downloading, otherwise None."""
    size_bytes: int
    """Total download size, shown to the owner before they agree to it."""
    name: str
    """Human name of the model, e.g. "NVIDIA Parakeet TDT 0.6B v3"."""
    source: str
    """Where the download comes from, e.g. "huggingface.co/<repo>"."""
    device: Device | None
    """Where the last transcription ran; None before the first one."""
    message: str | None
    """A plain sentence for the owner when something needs doing or went wrong."""


@dataclass(frozen=True)
class Transcript:
    text: str
    device: Device
    seconds: float
    """Time spent transcribing."""


class DictationEngine(Protocol):
    def status(self) -> DictationStatus: ...

    def start_download(self) -> DictationStatus:
        """Start the one-time model download in the background; idempotent."""
        ...

    def transcribe(self, wav: bytes) -> Transcript:
        """Text for a 16 kHz mono 16-bit PCM WAV. Raises ChamberlainError for agent- or
        owner-facing failures (no runtime, model not ready, bad or oversize audio)."""
        ...
