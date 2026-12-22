# Vendored scripts

temml.min.js: Temml 0.14.0 (MIT, see TEMML-LICENSE), LaTeX to native MathML. Built file
`dist/temml.min.js` from the official npm tarball https://registry.npmjs.org/temml/-/temml-0.14.0.tgz.
sha256 of temml.min.js: 56b4338176d39170692503b8b7ec630d3edf8e10861895658deb74aefb66af9d (167881 bytes).
It builds DOM nodes with createElementNS and sets styles through the CSSOM, so it runs under the
viewer's CSP (no inline styles, no eval, no innerHTML). Do not edit it; replace it from a new release.

jsQR.js: jsQR 1.4.0 (Apache-2.0, see JSQR-LICENSE, https://github.com/cozmo/jsQR), reads a QR code from
camera pixels. Built file `dist/jsQR.js` from the npm tarball `jsqr@1.4.0` (registry integrity
sha512-dxLob7q65Xg2DvstYkRpkYtmKm2sPJ9oFhrhmudT1dZvNFFTlroai3AWSpLey/w5vMcLBXRgOJsbXpdN9HzU/A==),
unpacked with no install script. sha256 of jsQR.js: bc40c8a15196236b2314db0856f72ca0b49980cd5413b8c852a7349f5fee0859
(256885 bytes). Plain computation: no network, no eval. `scan.js` loads it only when the scanner opens,
for a device that is not yet paired. Do not edit it; replace it from a new release.
