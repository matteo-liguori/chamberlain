"""Local dictation (docs/contracts/13-dictation.md). Nothing here downloads or loads a model."""

import hashlib
import io
import wave
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import BinaryIO

import pytest

from chamberlain.dictation import MAX_WAV_BYTES, SAMPLE_RATE
from chamberlain.dictation.engine import LocalDictation
from chamberlain.dictation.model import ModelFile, model_dir
from chamberlain.dictation.wav import WINDOW_SECONDS, split_at_pauses
from chamberlain.memory.sweeper import DATA_ROOT_LAYOUT, NEVER_SCANNED
from chamberlain.schema.errors import ChamberlainError, ErrorCode

GOOD = b"model bytes"
FILES = (ModelFile("model.bin", len(GOOD), hashlib.sha256(GOOD).hexdigest()),)


def _wav(*, rate: int = SAMPLE_RATE, channels: int = 1, width: int = 2, frames: int = 800) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(width)
        writer.setframerate(rate)
        writer.writeframes(bytes(frames * channels * width))
    return buffer.getvalue()


def _opener(content: bytes) -> Callable[[str], AbstractContextManager[BinaryIO]]:
    def open_(_url: str) -> AbstractContextManager[BinaryIO]:
        return nullcontext(io.BytesIO(content))

    return open_


class _Runner:
    def __init__(self, text: str) -> None:
        self.text = text

    def run(self, pcm: bytes) -> str:
        return self.text


def _engine(
    root: Path,
    *,
    opener: Callable[[str], AbstractContextManager[BinaryIO]] | None = None,
    runner_factory: Callable[[Path, str], _Runner] | None = None,
    gpu_provider: str | None = None,
    providers: Callable[[], list[str]] = list,
    runtime_tag: Callable[[], str] = lambda: "test",
) -> LocalDictation:
    return LocalDictation(
        root,
        files=FILES,
        opener=opener or _opener(GOOD),
        runner_factory=runner_factory or (lambda _directory, _provider: _Runner("x")),
        runtime_ready=lambda: True,
        gpu_provider=gpu_provider,
        providers=providers,
        runtime_tag=runtime_tag,
    )


def test_v4_a_download_that_does_not_match_its_checksum_is_refused_and_removed(
    tmp_path: Path,
) -> None:
    engine = _engine(tmp_path, opener=_opener(b"model bytes!"))
    engine.start_download()
    engine.wait_for_download(10)
    status = engine.status()
    assert status.model == "failed"
    assert status.message
    assert list(model_dir(tmp_path).iterdir()) == []


@pytest.mark.parametrize(
    ("wav", "code"),
    [
        (_wav(rate=44_100), ErrorCode.REQUEST_INVALID),
        (_wav(channels=2), ErrorCode.REQUEST_INVALID),
        (_wav(width=1), ErrorCode.REQUEST_INVALID),
        (b"not a wav file", ErrorCode.REQUEST_INVALID),
        (bytes(MAX_WAV_BYTES + 1), ErrorCode.REQUEST_TOO_LARGE),
    ],
)
def test_v2_audio_that_is_not_16khz_mono_16bit_wav_is_refused(
    tmp_path: Path, wav: bytes, code: ErrorCode
) -> None:
    engine = _engine(tmp_path)
    with pytest.raises(ChamberlainError) as raised:
        engine.transcribe(wav)
    assert raised.value.code is code


def test_v6_a_gpu_that_cannot_start_falls_back_to_the_cpu_and_the_transcript_says_so(
    tmp_path: Path,
) -> None:
    tried: list[str] = []

    def factory(_directory: Path, provider: str) -> _Runner:
        tried.append(provider)
        if provider == "Gpu":
            raise RuntimeError("no adapter")
        return _Runner("hello")

    engine = _engine(
        tmp_path,
        opener=_opener(GOOD),
        runner_factory=factory,
        gpu_provider="Gpu",
        providers=lambda: ["Gpu", "Cpu"],
        runtime_tag=lambda: "1.0",
    )
    engine.start_download()
    engine.wait_for_download(10)
    first = engine.transcribe(_wav())
    assert (first.text, first.device) == ("hello", "cpu")
    assert engine.status().device == "cpu"
    # The failure is remembered: a new engine does not try the GPU again on this runtime.
    tried.clear()
    again = _engine(
        tmp_path,
        runner_factory=factory,
        gpu_provider="Gpu",
        providers=lambda: ["Gpu", "Cpu"],
        runtime_tag=lambda: "1.0",
    )
    assert again.transcribe(_wav()).device == "cpu"
    assert "Gpu" not in tried


def test_v5_long_audio_is_cut_in_a_pause_never_through_speech() -> None:
    seconds = WINDOW_SECONDS + 20
    loud = bytes([0x00, 0x40]) * (seconds * SAMPLE_RATE)  # constant tone, 16384 per sample
    quiet_from = (WINDOW_SECONDS - 5) * SAMPLE_RATE * 2
    pcm = loud[:quiet_from] + bytes(SAMPLE_RATE // 10 * 2) + loud[quiet_from + SAMPLE_RATE // 5 :]
    parts = split_at_pauses(pcm)
    assert b"".join(parts) == pcm
    assert len(parts) == 2
    assert len(parts[0]) <= WINDOW_SECONDS * SAMPLE_RATE * 2
    assert quiet_from <= len(parts[0]) <= quiet_from + SAMPLE_RATE // 10 * 2


def test_the_model_folder_is_part_of_the_data_root_layout(tmp_path: Path) -> None:
    # A folder outside the fixed layout is quarantined by the storage sweep (M-25), which
    # silently removes a downloaded model and makes the owner download it again.
    top = model_dir(tmp_path).relative_to(tmp_path).parts[0]
    assert top in DATA_ROOT_LAYOUT
    assert top in NEVER_SCANNED
