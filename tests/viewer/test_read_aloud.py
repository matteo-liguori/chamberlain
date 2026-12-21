"""Read aloud's one-time voice download: what reaches the voice runtime is the pinned archive."""

import hashlib
import io
import tarfile
import wave
from collections.abc import Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import BinaryIO

import pytest

from chamberlain.dictation.model import ModelFile
from chamberlain.readaloud import engine as readaloud
from chamberlain.schema.errors import ChamberlainError


def packed_voice() -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:bz2") as archive:
        entry = tarfile.TarInfo(f"{readaloud.VOICE}/tokens.txt")
        entry.size = 3
        archive.addfile(entry, io.BytesIO(b"abc"))
    return out.getvalue()


class FakeVoice:
    def say(self, text: str, speed: float) -> tuple[Sequence[float], int]:
        return [0.0, 2.0, -2.0], 8000


@pytest.mark.parametrize("tampered", [False, True])
def test_only_the_pinned_archive_is_unpacked_and_spoken(tmp_path: Path, tampered: bool) -> None:
    served = packed_voice()
    pinned = hashlib.sha256(b"other" if tampered else served).hexdigest()

    def opener(url: str) -> AbstractContextManager[BinaryIO]:
        return io.BytesIO(served)

    voice = readaloud.LocalReadAloud(
        tmp_path,
        archive=ModelFile("voice.tar.bz2", len(served), pinned),
        opener=opener,
        voice_factory=lambda directory: FakeVoice(),
        runtime_ready=lambda: True,
    )
    voice.start_download()
    voice.wait_for_download(10)
    left = sorted(path.name for path in readaloud.voices_dir(tmp_path).iterdir())
    if tampered:
        assert voice.status().model == "failed"
        assert left == []
        with pytest.raises(ChamberlainError):
            voice.speak("Hello", 1.0)
        return
    assert voice.status().model == "ready"
    assert left == [readaloud.VOICE]
    with wave.open(io.BytesIO(voice.speak("Hello", 1.0))) as wav:
        assert (wav.getframerate(), wav.getnframes()) == (8000, 3)
