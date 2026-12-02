# Vendored scripts

temml.min.js: Temml 0.14.0 (MIT, see TEMML-LICENSE), LaTeX to native MathML. Built file
`dist/temml.min.js` from the official npm tarball https://registry.npmjs.org/temml/-/temml-0.14.0.tgz.
sha256 of temml.min.js: 56b4338176d39170692503b8b7ec630d3edf8e10861895658deb74aefb66af9d (167881 bytes).
It builds DOM nodes with createElementNS and sets styles through the CSSOM, so it runs under the
viewer's CSP (no inline styles, no eval, no innerHTML). Do not edit it; replace it from a new release.
