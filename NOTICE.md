# Third-party notices

## NVIDIA Parakeet TDT 0.6B v3 (optional voice input)

Chamberlain's optional local dictation (`pip install "chamberlain[dictation]"`, then a one-time
download from inside the viewer or `chamberlain dictation download`) uses the speech model
**NVIDIA Parakeet TDT 0.6B v3** (`nvidia/parakeet-tdt-0.6b-v3`), (c) NVIDIA Corporation,
licensed under the [Creative Commons Attribution 4.0 International licence (CC-BY-4.0)](https://creativecommons.org/licenses/by/4.0/).

The model is fetched, not bundled. Chamberlain downloads the int8 ONNX conversion by
istupakov (`istupakov/parakeet-tdt-0.6b-v3-onnx` on Hugging Face, also CC-BY-4.0) at a fixed
revision and verifies its checksums. Changes from the original: converted to ONNX and quantised
to 8-bit integers. It is run with
[`onnx-asr`](https://github.com/istupakov/onnx-asr) (MIT) and
[ONNX Runtime](https://github.com/microsoft/onnxruntime) (MIT).
