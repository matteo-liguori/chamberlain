# chamberlain_dev

The developer package: what the owner needs to build and check Chamberlain, kept out of the
install a user gets. Nothing in `chamberlain` imports it; it adds to the core only through the
`chamberlain.commands` entry-point group.

Install both, from the repository root:

    pip install -e . -e ./dev

It holds:

- `fakes/`: the in-memory mail, calendar and contacts the tests run against.
- `livetest/`: `chamberlain live-test` and `chamberlain add-test-calendar` (docs/live-test.md).
- `importer/`: `chamberlain migrate`, `import` and `cards`, the v1 importer. Frozen and untested.
- `gate.py`: the gate, `python -m chamberlain_dev.gate check` (format, lint, types, tests).

Its tests are in the repository's `tests/` beside the core's (`tests/livetest/`; the fakes are
exercised by the core tests that use them). The root `pyproject.toml` configures ruff, pyright
and pytest for both packages.
