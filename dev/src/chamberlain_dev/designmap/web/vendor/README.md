# Vendored layout library

`dagre.min.js`: `@dagrejs/dagre` 1.1.4 (MIT, licence in `dagre.LICENSE`), `dist/dagre.min.js`
with its graph library built in. It is only used to place the boxes of a graph in layers
with few crossing arrows; the page draws and moves everything itself.

Source: the npm tarball `https://registry.npmjs.org/@dagrejs/dagre/-/dagre-1.1.4.tgz`,
checked against the registry's integrity value
`sha512-QUTc54Cg/wvmlEUxB+uvoPVKFazM1H18kVHBQNmK2NbrDR5ihOCR6CXLnDSZzMcSQKJtabPUWridBOlJM3WkDg==`.
Fetched on 8 Dec 2026 for the design map. The file is copied into the page when it is built, so
the page needs no network. To update: fetch the new tarball, check its integrity, replace the
file and this note.
