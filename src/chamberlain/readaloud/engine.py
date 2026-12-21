"""The local voice: download once, then turn passages of text into speech on this computer.

A Piper voice run by `sherpa-onnx`, under `<data_root>/models/read-aloud`. The download is one
pinned archive, refused unless its size and sha256 match and unpacked only then. `sherpa-onnx`
is optional and imported when a voice is first loaded. It stays below version 2, which dropped
the eSpeak pronunciation these voices need.
"""

import importlib
import importlib.util
import io
import logging
import os
import shutil
import tarfile
import threading
import wave
from array import array
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from chamberlain.dataroot import MODELS_DIR
from chamberlain.dictation.model import (
    ChecksumMismatch,
    ModelFile,
    Opener,
    Progress,
    clear_partials,
    fetch_file,
    open_url,
)
from chamberlain.readaloud import MAX_CHARS, ReadAloudStatus, VoiceState
from chamberlain.schema.errors import ChamberlainError, ErrorCode

log = logging.getLogger(__name__)

VOICE = "vits-piper-en_GB-cori-medium"
VOICE_NAME = "Cori (British English, Piper)"
SOURCE = "github.com/k2-fsa/sherpa-onnx"
ARCHIVE = ModelFile(
    f"{VOICE}.tar.bz2",
    67_257_412,
    "49c9a5361bbdd95d7ca9687c4de11e5908481f65e7c7c368960df79949fdac2b",
)
INSTALL_HINT = 'Install it with: pip install "chamberlain[read-aloud]"'
_MISSING = f"The voice component is not installed on this computer. {INSTALL_HINT}"


def archive_url(name: str) -> str:
    return f"https://{SOURCE}/releases/download/tts-models/{name}"


def voices_dir(data_root: Path) -> Path:
    return data_root / MODELS_DIR / "read-aloud"


class Voice(Protocol):
    def say(self, text: str, speed: float) -> tuple[Sequence[float], int]:
        """Samples from -1 to 1, and how many there are to a second."""
        ...


class _SherpaVoice:
    def __init__(self, tts: Any) -> None:
        self._tts = tts

    def say(self, text: str, speed: float) -> tuple[Sequence[float], int]:
        audio = self._tts.generate(text, sid=0, speed=speed)
        return audio.samples, int(audio.sample_rate)


def load_sherpa(directory: Path) -> Voice:
    sherpa = importlib.import_module("sherpa_onnx")
    vits = sherpa.OfflineTtsVitsModelConfig(
        model=str(directory / "en_GB-cori-medium.onnx"),
        tokens=str(directory / "tokens.txt"),
        data_dir=str(directory / "espeak-ng-data"),
    )
    config = sherpa.OfflineTtsConfig(
        model=sherpa.OfflineTtsModelConfig(vits=vits, num_threads=4), max_num_sentences=1
    )
    # sherpa-onnx can end the whole process on a bad config, so ask it first.
    if not config.validate():
        raise RuntimeError("the voice files are not usable")
    return _SherpaVoice(sherpa.OfflineTts(config))


def runtime_installed() -> bool:
    return importlib.util.find_spec("sherpa_onnx") is not None


class LocalReadAloud:
    """`ReadAloudEngine` backed by one Piper voice under the data root."""

    def __init__(
        self,
        data_root: Path,
        *,
        archive: ModelFile = ARCHIVE,
        opener: Opener = open_url,
        voice_factory: Callable[[Path], Voice] = load_sherpa,
        runtime_ready: Callable[[], bool] = runtime_installed,
        wrap: Callable[[Callable[[], None]], Callable[[], None]] = lambda work: work,
    ) -> None:
        self._folder = voices_dir(data_root)
        self._voice_dir = self._folder / VOICE
        self._archive = archive
        self._opener = opener
        self._factory = voice_factory
        self._runtime_ready = runtime_ready
        self._wrap = wrap
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._progress = Progress()
        self._thread: threading.Thread | None = None
        self._failure: str | None = None
        self._voice: Voice | None = None

    # -- status and download --------------------------------------------------------------

    def status(self) -> ReadAloudStatus:
        runtime = self._runtime_ready()
        with self._state_lock:
            downloading = self._thread is not None and self._thread.is_alive()
            failure = self._failure
        state: VoiceState = "absent"
        message: str | None = None
        progress: float | None = None
        if downloading:
            state = "downloading"
            progress = min(1.0, self._progress.received / self._archive.size)
        elif self._voice_dir.is_dir():
            state = "ready"
        elif failure:
            state = "failed"
            message = failure
        return ReadAloudStatus(
            runtime=runtime,
            model=state,
            progress=progress,
            size_bytes=self._archive.size,
            name=VOICE_NAME,
            source=SOURCE,
            message=message if runtime else _MISSING,
        )

    def start_download(self) -> ReadAloudStatus:
        with self._state_lock:
            running = self._thread is not None and self._thread.is_alive()
            if not running and not self._voice_dir.is_dir():
                self._failure = None
                self._progress.reset()
                self._thread = threading.Thread(
                    target=self._wrap(self._download), name="voice-download", daemon=True
                )
                self._thread.start()
        return self.status()

    def wait_for_download(self, timeout: float | None = None) -> None:
        """Block until a running download ends (for tests)."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _download(self) -> None:
        try:
            clear_partials(self._folder)
            for stale in self._folder.glob("unpack-*"):
                shutil.rmtree(stale, ignore_errors=True)
            fetch_file(
                self._archive, self._folder, self._opener, self._progress.add, url=archive_url
            )
            self._unpack()
        except ChecksumMismatch:
            self._fail(
                "The downloaded voice failed its checksum and was discarded. Try again later."
            )
        except Exception as error:
            log.warning("voice download failed: %s", error)
            self._fail("The voice could not be downloaded. Check the connection and retry.")

    def _unpack(self) -> None:
        """Unpack the verified archive aside, then move the whole voice into place, so a voice
        folder that exists is a complete one."""
        packed = self._folder / self._archive.name
        staging = self._folder / f"unpack-{uuid4().hex}"
        try:
            with tarfile.open(packed) as archive:
                archive.extractall(staging, filter="data")
            os.replace(staging / VOICE, self._voice_dir)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
            packed.unlink(missing_ok=True)

    def _fail(self, message: str) -> None:
        with self._state_lock:
            self._failure = message

    # -- speaking -------------------------------------------------------------------------

    def speak(self, text: str, speed: float) -> bytes:
        text = " ".join(text.split())
        if not text:
            raise ChamberlainError(ErrorCode.REQUEST_INVALID, "There is nothing to read.")
        if len(text) > MAX_CHARS:
            raise ChamberlainError(
                ErrorCode.REQUEST_TOO_LARGE, "That passage is too long to read in one piece."
            )
        if not self._runtime_ready():
            raise ChamberlainError(ErrorCode.SOURCE_NOT_CONFIGURED, _MISSING)
        if not self._voice_dir.is_dir():
            raise ChamberlainError(
                ErrorCode.SOURCE_NOT_CONFIGURED, "The voice has not been downloaded yet."
            )
        try:
            with self._lock:
                if self._voice is None:
                    self._voice = self._factory(self._voice_dir)
                samples, rate = self._voice.say(text, speed)
        except Exception as error:
            log.warning("read aloud failed: %s", error)
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE,
                "The voice could not read that passage.",
                detail=repr(error),
            ) from None
        return _wav(samples, rate)


def _wav(samples: Sequence[float], rate: int) -> bytes:
    pcm = array("h", (round(max(-1.0, min(1.0, value)) * 32767) for value in samples))
    out = io.BytesIO()
    with wave.open(out, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(pcm.tobytes())
    return out.getvalue()
