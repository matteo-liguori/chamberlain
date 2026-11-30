"""The pinned speech model and its download.

Contract: docs/contracts/13-dictation.md (V-3, V-4).

NVIDIA Parakeet TDT 0.6B v3 (CC-BY-4.0), converted to ONNX by istupakov for the `onnx-asr`
package. Only the int8 files that `onnx-asr` loads are fetched; its audio preprocessor ships
inside the package. Every file is fetched from a fixed commit and refused unless its size and
sha256 match, so a changed or tampered upstream can never reach the speech runtime.
"""

import hashlib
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
        with opener(file_url(file.name)) as source, pending.open("wb") as out:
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
