"""The local speech engine: download once, then turn WAV recordings into text on this computer.

The viewer imports `LocalDictation`
lazily; the speech runtime itself is imported only when a model is first loaded.
"""

import json
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from chamberlain.dictation import Device, DictationStatus, Transcript
from chamberlain.dictation._runtime import (
    CPU_PROVIDER,
    DEFAULT_GPU_PROVIDER,
    Runner,
    RunnerFactory,
    available_providers,
    load_onnx_asr,
    runtime_installed,
    runtime_version,
)
from chamberlain.dictation.model import (
    FILES,
    MODEL_NAME,
    SOURCE,
    BackgroundDownload,
    ModelFile,
    Opener,
    clear_partials,
    fetch_file,
    is_complete,
    model_dir,
    open_url,
    total_size,
)
from chamberlain.dictation.wav import pcm_from_wav, split_at_pauses
from chamberlain.schema.errors import ChamberlainError, ErrorCode

log = logging.getLogger(__name__)

INSTALL_HINT = 'Install it with: pip install "chamberlain[dictation]"'
_WARM_UP = bytes(16_000)
"""Half a second of silence, run once after loading, so a broken GPU shows up first."""
_GPU_FAILED = "gpu-failed.json"
_MISSING = f"The speech component is not installed on this computer. {INSTALL_HINT}"


class LocalDictation:
    """`DictationEngine` backed by Parakeet TDT 0.6B v3 (int8 ONNX) under `<data_root>/models`."""

    def __init__(
        self,
        data_root: Path,
        *,
        files: tuple[ModelFile, ...] = FILES,
        opener: Opener = open_url,
        runner_factory: RunnerFactory = load_onnx_asr,
        runtime_ready: Callable[[], bool] = runtime_installed,
        gpu_provider: str | None = DEFAULT_GPU_PROVIDER,
        providers: Callable[[], list[str]] = available_providers,
        runtime_tag: Callable[[], str] = runtime_version,
        wrap: Callable[[Callable[[], None]], Callable[[], None]] = lambda work: work,
    ) -> None:
        self._directory = model_dir(data_root)
        self._files = files
        self._opener = opener
        self._factory = runner_factory
        self._runtime_ready = runtime_ready
        self._gpu_provider = gpu_provider
        self._providers = providers
        self._runtime_tag = runtime_tag
        self._lock = threading.Lock()
        self._download = BackgroundDownload(
            self._fetch,
            ready=lambda: is_complete(self._directory, self._files),
            size=total_size(files),
            name="dictation-download",
            what="dictation model",
            log=log,
            mismatch=lambda error: (
                "The downloaded speech model did not match its checksum and was discarded. "
                f"Try again later. ({error})"
            ),
            failed="The speech model could not be downloaded. Check the connection and retry.",
            wrap=wrap,
        )
        self._runner: Runner | None = None
        self._runner_device: Device | None = None
        self._cpu_runner: Runner | None = None
        self._gpu_failed = False
        self._last_device: Device | None = None

    # -- status and download --------------------------------------------------------------

    def status(self) -> DictationStatus:
        runtime = self._runtime_ready()
        state, progress, message = self._download.state()
        return DictationStatus(
            runtime=runtime,
            model=state,
            progress=progress,
            size_bytes=total_size(self._files),
            name=MODEL_NAME,
            source=SOURCE,
            device=self._last_device,
            message=message if runtime else _MISSING,
        )

    def start_download(self) -> DictationStatus:
        self._download.start()
        return self.status()

    def wait_for_download(self, timeout: float | None = None) -> None:
        """Block until a running download ends (for the command line and tests)."""
        self._download.wait(timeout)

    def _fetch(self, advance: Callable[[int], None]) -> None:
        clear_partials(self._directory)
        for file in self._files:
            fetch_file(file, self._directory, self._opener, advance)

    # -- transcription --------------------------------------------------------------------

    def transcribe(self, wav: bytes) -> Transcript:
        pcm = pcm_from_wav(wav)
        if not self._runtime_ready():
            raise ChamberlainError(ErrorCode.SOURCE_NOT_CONFIGURED, _MISSING)
        if not is_complete(self._directory, self._files):
            if self.status().model == "downloading":
                raise ChamberlainError(
                    ErrorCode.SOURCE_UNAVAILABLE,
                    "The speech model is still downloading. Try again when it finishes.",
                )
            raise ChamberlainError(
                ErrorCode.SOURCE_NOT_CONFIGURED,
                "The speech model has not been downloaded yet. Download it first.",
            )
        with self._lock:
            started = time.monotonic()
            text, device = self._run(pcm)
            elapsed = time.monotonic() - started
        self._last_device = device
        return Transcript(text=text, device=device, seconds=round(elapsed, 3))

    def _run(self, pcm: bytes) -> tuple[str, Device]:
        try:
            runner, device = self._loaded()
            pieces = split_at_pauses(pcm)
            try:
                return self._join(runner, pieces), device
            except Exception as error:
                if device != "gpu":
                    raise
                # This recording only: the GPU stays in use unless it cannot load or warm up.
                log.warning("dictation failed on the GPU for one recording: %s", error)
                return self._join(self._cpu(), pieces), "cpu"
        except ChamberlainError:
            raise
        except Exception as error:
            log.warning("dictation failed: %s", error)
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE,
                "The speech engine could not transcribe that recording.",
                detail=repr(error),
            ) from None

    @staticmethod
    def _join(runner: Runner, pieces: list[bytes]) -> str:
        return " ".join(text for piece in pieces if (text := runner.run(piece)))

    def _cpu(self) -> Runner:
        if self._cpu_runner is None:
            runner = self._factory(self._directory, CPU_PROVIDER)
            runner.run(_WARM_UP)
            self._cpu_runner = runner
        return self._cpu_runner

    def _loaded(self) -> tuple[Runner, Device]:
        if self._runner is not None and self._runner_device is not None:
            return self._runner, self._runner_device
        if self._gpu_provider is not None and self._gpu_usable():
            try:
                runner = self._factory(self._directory, self._gpu_provider)
                runner.run(_WARM_UP)
            except Exception as error:
                log.warning("dictation could not start on the GPU, using the CPU: %s", error)
                self._remember_gpu_failure()
            else:
                self._runner, self._runner_device = runner, "gpu"
                return runner, "gpu"
        self._runner, self._runner_device = self._cpu(), "cpu"
        return self._runner, "cpu"

    def _gpu_usable(self) -> bool:
        return (
            not self._gpu_failed
            and self._gpu_provider in self._providers()
            and self._recorded_failure() != self._runtime_tag()
        )

    def _recorded_failure(self) -> str | None:
        """The runtime version on which the GPU last failed, so a new runtime tries it again."""
        try:
            value = json.loads((self._directory / _GPU_FAILED).read_text(encoding="utf-8"))
            return str(value["runtime"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _remember_gpu_failure(self) -> None:
        self._gpu_failed = True
        try:
            (self._directory / _GPU_FAILED).write_text(
                json.dumps({"runtime": self._runtime_tag()}), encoding="utf-8"
            )
        except OSError:
            log.warning("could not record the GPU failure", exc_info=True)
