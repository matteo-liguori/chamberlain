"""Check that recorded audio is what the engine expects, before any model sees it.

Contract: docs/contracts/13-dictation.md (V-2).
"""

import io
import wave
from array import array

from chamberlain.dictation import MAX_WAV_BYTES, SAMPLE_RATE
from chamberlain.schema.errors import ChamberlainError, ErrorCode


def pcm_from_wav(wav: bytes) -> bytes:
    """The 16-bit little-endian mono samples of a 16 kHz PCM WAV, or ChamberlainError."""
    if len(wav) > MAX_WAV_BYTES:
        raise ChamberlainError(
            ErrorCode.REQUEST_TOO_LARGE,
            "That recording is longer than ten minutes. Dictate it in shorter pieces.",
        )
    try:
        with wave.open(io.BytesIO(wav), "rb") as reader:
            shape = (reader.getnchannels(), reader.getsampwidth(), reader.getframerate())
            compression = reader.getcomptype()
            pcm = reader.readframes(reader.getnframes())
    except (wave.Error, EOFError):
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID, "That recording is not a readable WAV file."
        ) from None
    if shape != (1, 2, SAMPLE_RATE) or compression != "NONE":
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            "The recording must be 16 kHz mono 16-bit WAV audio.",
        )
    if len(pcm) < 2:
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "That recording is empty.")
    return pcm


WINDOW_SECONDS = 120
"""Longest stretch given to the model at once (the ONNX encoder fails past about 8 minutes)."""
_SEARCH_SECONDS = 15
_FRAME = SAMPLE_RATE // 50


def split_at_pauses(pcm: bytes) -> list[bytes]:
    """The samples cut into windows of at most `WINDOW_SECONDS`, each cut at the quietest 20 ms
    in the last `_SEARCH_SECONDS`, so a word is not split in two."""
    window = WINDOW_SECONDS * SAMPLE_RATE * 2
    parts: list[bytes] = []
    start = 0
    while len(pcm) - start > window:
        lo = start + window - _SEARCH_SECONDS * SAMPLE_RATE * 2
        samples = array("h")
        samples.frombytes(pcm[lo : start + window])
        quietest = min(
            range(0, len(samples) - _FRAME + 1, _FRAME),
            key=lambda at: sum(abs(value) for value in samples[at : at + _FRAME]),
        )
        cut = lo + (quietest + _FRAME // 2) * 2
        parts.append(pcm[start:cut])
        start = cut
    parts.append(pcm[start:])
    return parts
