# 13 - Dictation

Voice input for the viewer. The viewer records speech and sends 16 kHz mono 16-bit PCM WAV; a local
engine turns it into text on this computer. Nothing here sends audio anywhere else. The interface
is `src/chamberlain/dictation/__init__.py`; the engine is `chamberlain.dictation.engine.LocalDictation`.

- **V-1** The speech runtime is the optional extra `chamberlain[dictation]` (`onnx-asr` plus
  `onnxruntime-directml` on Windows, `onnxruntime` elsewhere). Chamberlain imports and type-checks
  without it; only `_runtime.py` touches it, through `importlib`, and only when a model loads.
  Without it `status().runtime` is false and `transcribe` raises `source.not_configured` with
  the install command.
- **V-2** `transcribe` accepts only 16 kHz mono 16-bit PCM WAV of at most `MAX_WAV_BYTES`;
  anything else is `request.invalid` or `request.too_large` with a plain sentence for the owner.
  The model fails on audio longer than about eight minutes, so recordings are cut into windows of
  at most two minutes, each cut at the quietest 20 ms of the last 15 seconds, and the texts joined.
- **V-3** The model is NVIDIA Parakeet TDT 0.6B v3 (English, Italian and 23 other European
  languages, with punctuation), int8 ONNX as converted for `onnx-asr`. Four files totalling
  670,480,039 bytes, each pinned by size and sha256, at a fixed Hugging Face commit
  (`istupakov/parakeet-tdt-0.6b-v3-onnx`, see `dictation/model.py`), stored under
  `<data root>/models/dictation/<model id>/`. The audio preprocessor ships inside `onnx-asr`.
- **V-4** The download is explicit (never started by `status` or `transcribe`), runs in a
  background thread, reports progress through `status()` and is idempotent. Each file is written
  to a temporary name, verified, then renamed. A size or checksum mismatch is refused and the
  file removed; status becomes `failed` with a sentence for the owner.
- **V-5** The model loads once, on first use, and is kept. Transcription is serialised by a lock.
- **V-6** On Windows the model first loads on DirectML (high-performance adapter), elsewhere on
  the CPU (CoreML is not used: not verified with this model). The load is
  checked with a short warm-up. If the GPU cannot load or warm up, the engine uses the CPU from then on and
  records the failure beside the model against the `onnxruntime` version, so the GPU is tried
  again after a runtime upgrade. If the GPU fails on one recording, only that recording is
  retried on the CPU. `Transcript.device`
  and `status().device` name the device that actually ran.
- **V-7** `chamberlain dictation status|download|transcribe WAV` exercises the engine by hand.
- **V-8** The model is licensed CC-BY-4.0; the attribution is in `NOTICE.md`.
