"""The pinned speech model and its download. The read-aloud voice downloads the same way.

NVIDIA Parakeet TDT 0.6B v3 (CC-BY-4.0), converted to ONNX by istupakov for the `onnx-asr`
package. Only the int8 files that `onnx-asr` loads are fetched; its audio preprocessor ships
inside the package. Every file is fetched from a fixed commit and refused unless its size and
sha256 match, so a changed or tampered upstream can never reach the speech runtime.
"""

import hashlib
import logging
import os
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from urllib.request import urlopen
from uuid import uuid4

from chamberlain.dataroot import MODELS_DIR
from chamberlain.dictation import ModelState

MODEL_ID = "parakeet-tdt-0.6b-v3-int8"
MODEL_NAME = "NVIDIA Parakeet TDT 0.6B v3"
REPOSITORY = "istupakov/parakeet-tdt-0.6b-v3-onnx"
REVISION = "8f23f0c03c8761650bdb5b40aaf3e40d2c15f1ce"
SOURCE = f"huggingface.co/{REPOSITORY}"
_CHUNK = 1 << 20


@dataclass(frozen=True)
class ModelFile:
    name: str
    size: int
    sha256: str


FILES: tuple[ModelFile, ...] = (
    ModelFile(
        "encoder-model.int8.onnx",
        652_183_999,
        "6139d2fa7e1b086097b277c7149725edbab89cc7c7ae64b23c741be4055aff09",
    ),
    ModelFile(
        "decoder_joint-model.int8.onnx",
        18_202_004,
        "eea7483ee3d1a30375daedc8ed83e3960c91b098812127a0d99d1c8977667a70",
    ),
    ModelFile(
        "vocab.txt",
        93_939,
        "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d",
    ),
    ModelFile(
        "config.json",
        97,
        "666903c76b9798caf2c210afd4f6cd60b08a8dbf9800ec8d7a3bc0d2148ac466",
    ),
)

Opener = Callable[[str], AbstractContextManager[BinaryIO]]


def open_url(url: str) -> AbstractContextManager[BinaryIO]:
    return urlopen(url, timeout=60)


def model_dir(data_root: Path) -> Path:
    return data_root / MODELS_DIR / "dictation" / MODEL_ID


def file_url(name: str) -> str:
    return f"https://huggingface.co/{REPOSITORY}/resolve/{REVISION}/{name}"


def total_size(files: tuple[ModelFile, ...] = FILES) -> int:
    return sum(file.size for file in files)


def is_complete(directory: Path, files: tuple[ModelFile, ...] = FILES) -> bool:
    """Every file is present at its pinned size (the hash was checked when it was written)."""
    return all(
        (path := directory / file.name).is_file() and path.stat().st_size == file.size
        for file in files
    )


class ChecksumMismatch(Exception):
    """A downloaded file is not the pinned one; it has been removed."""


def fetch_file(
    file: ModelFile,
    directory: Path,
    opener: Opener,
    advance: Callable[[int], None],
    url: Callable[[str], str] = file_url,
) -> None:
    """Download one file beside its final name, verify it, then rename it into place."""
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / file.name
    if target.is_file() and target.stat().st_size == file.size:
        advance(file.size)
        return
    pending = directory / f"{file.name}.{uuid4().hex}.part"
    digest = hashlib.sha256()
    received = 0
    try:
        with opener(url(file.name)) as source, pending.open("wb") as out:
            while chunk := source.read(_CHUNK):
                received += len(chunk)
                if received > file.size:
                    break
                digest.update(chunk)
                out.write(chunk)
                advance(len(chunk))
            out.flush()
            os.fsync(out.fileno())
        if received != file.size or digest.hexdigest() != file.sha256:
            raise ChecksumMismatch(file.name)
        os.replace(pending, target)
    finally:
        pending.unlink(missing_ok=True)


def clear_partials(directory: Path) -> None:
    if directory.is_dir():
        for stale in directory.glob("*.part"):
            stale.unlink(missing_ok=True)


class Progress:
    """Bytes received so far, readable from another thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._bytes = 0

    def add(self, count: int) -> None:
        with self._lock:
            self._bytes += count

    def reset(self) -> None:
        with self._lock:
            self._bytes = 0

    @property
    def received(self) -> int:
        with self._lock:
            return self._bytes


class BackgroundDownload:
    """One download at a time on a daemon thread: whether it runs, how far it is, why it failed.

    `fetch` does the downloading and reports the bytes it receives. `ready` says whether what it
    fetches is already there. `mismatch` and `failed` are what the owner reads after a failure.
    """

    def __init__(
        self,
        fetch: Callable[[Callable[[int], None]], None],
        *,
        ready: Callable[[], bool],
        size: int,
        name: str,
        what: str,
        log: logging.Logger,
        mismatch: Callable[[ChecksumMismatch], str],
        failed: str,
        wrap: Callable[[Callable[[], None]], Callable[[], None]],
    ) -> None:
        self._fetch = fetch
        self._ready = ready
        self._size = size
        self._name = name
        self._what = what
        self._log = log
        self._mismatch = mismatch
        self._failed = failed
        self._wrap = wrap
        self._lock = threading.Lock()
        self._progress = Progress()
        self._thread: threading.Thread | None = None
        self._failure: str | None = None

    def _running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def state(self) -> tuple[ModelState, float | None, str | None]:
        """The state, the share received while downloading, and the failure's message."""
        with self._lock:
            downloading = self._running()
            failure = self._failure
        if downloading:
            share = min(1.0, self._progress.received / self._size) if self._size else 1.0
            return "downloading", share, None
        if self._ready():
            return "ready", None, None
        if failure:
            return "failed", None, failure
        return "absent", None, None

    def start(self) -> None:
        with self._lock:
            if not self._running() and not self._ready():
                self._failure = None
                self._progress.reset()
                self._thread = threading.Thread(
                    target=self._wrap(self._run), name=self._name, daemon=True
                )
                self._thread.start()

    def wait(self, timeout: float | None = None) -> None:
        """Block until a running download ends."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _run(self) -> None:
        try:
            self._fetch(self._progress.add)
        except ChecksumMismatch as error:
            self._fail(self._mismatch(error))
        except Exception as error:
            self._log.warning("%s download failed: %s", self._what, error)
            self._fail(self._failed)

    def _fail(self, message: str) -> None:
        with self._lock:
            self._failure = message
