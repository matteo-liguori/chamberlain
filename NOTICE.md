# Third-party notices

## jsQR (pairing a device by scanning a QR code)

The viewer's page for an unpaired device reads the PC's pairing QR code with the device's camera
using **jsQR** 1.4.0 by Cosmo Wolfe and contributors (<https://github.com/cozmo/jsQR>), licensed under the
[Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0). The unmodified `dist/jsQR.js` is
vendored in `src/chamberlain/surface/viewer/static/vendor/` with its licence (`JSQR-LICENSE`); see the
README there.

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

## Piper voice "cori" (optional read aloud)

Chamberlain's optional read aloud (`pip install "chamberlain[read-aloud]"`, then a one-time
download from inside the viewer) uses the **Piper** voice `en_GB-cori-medium`, made by Bryce
Beattie from public-domain LibriVox recordings; its model card gives the dataset as public domain.

The voice is fetched, not bundled: Chamberlain downloads the `sherpa-onnx` packaging of it from
that project's GitHub releases and verifies its checksum. It is run with
[`sherpa-onnx`](https://github.com/k2-fsa/sherpa-onnx) 1.x (Apache-2.0), which includes
[eSpeak NG](https://github.com/espeak-ng/espeak-ng) (GPL-3.0-or-later) for pronunciation.
