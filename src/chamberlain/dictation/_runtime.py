"""The only code that touches `onnx_asr` and `onnxruntime`, both untyped and optional.

Contract: docs/contracts/13-dictation.md (V-5). Modules load inside functions, through
`importlib`, so the package imports and type-checks without the `dictation` extra.
"""

import importlib
import importlib.util
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from chamberlain.dictation import SAMPLE_RATE

GPU_PROVIDER = "DmlExecutionProvider"
CPU_PROVIDER = "CPUExecutionProvider"
DEFAULT_GPU_PROVIDER: str | None = GPU_PROVIDER if sys.platform == "win32" else None
"""DirectML is the GPU route on Windows; elsewhere dictation runs on the CPU."""


class Runner(Protocol):
    def run(self, pcm: bytes) -> str:
        """Text for 16 kHz mono 16-bit little-endian samples."""
        ...


RunnerFactory = Callable[[Path, str], Runner]
"""Load the model onto one execution provider; raises if it cannot be created."""


def runtime_installed() -> bool:
    return all(
        importlib.util.find_spec(name) is not None for name in ("onnx_asr", "onnxruntime", "numpy")
    )


def runtime_version() -> str:
    return str(importlib.import_module("onnxruntime").__version__)


def available_providers() -> list[str]:
    return [str(name) for name in importlib.import_module("onnxruntime").get_available_providers()]


class _OnnxAsrRunner:
    def __init__(self, model: Any, numpy: Any) -> None:
        self._model = model
        self._numpy = numpy

    def run(self, pcm: bytes) -> str:
        numpy = self._numpy
        samples = numpy.frombuffer(pcm, dtype="<i2").astype(numpy.float32) / 32768.0
        return str(self._model.recognize(samples, sample_rate=SAMPLE_RATE)).strip()


def load_onnx_asr(directory: Path, provider: str) -> Runner:
    """Load the int8 Parakeet model from `directory` on `provider` (`onnx-asr` does the rest)."""
    onnx_asr = importlib.import_module("onnx_asr")
    numpy = importlib.import_module("numpy")
    importlib.import_module("onnxruntime").set_default_logger_severity(3)  # errors only
    # DirectML otherwise takes adapter 0, which on some machines is the integrated GPU.
    chosen: Any = (provider, {"performance_preference": "high_performance"})
    if provider != GPU_PROVIDER:
        chosen = provider
    model = onnx_asr.load_model(
        "nemo-parakeet-tdt-0.6b-v3", directory, quantization="int8", providers=[chosen]
    )
    return _OnnxAsrRunner(model, numpy)
