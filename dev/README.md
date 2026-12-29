# chamberlain_dev

The developer package: what the owner needs to build and check Chamberlain, kept out of the
install a user gets. Nothing in `chamberlain` imports it; it adds to the core only through the
`chamberlain.commands` entry-point group.

Install both, from the repository root:

    pip install -e ".[dev]" -e ./dev

The gate must pass before any work is merged. The type checker fetches its engine through Node the
first time, so Node must be on the path. `gate fix` applies the formatter and the safe lint fixes.

    python -m chamberlain_dev.gate check

It holds:

- `fakes/`: the in-memory mail, calendar and contacts the tests run against.
- `livetest/`: `chamberlain live-test` and `chamberlain add-test-calendar` (docs/live-test.md).
- `importer/`: `chamberlain migrate`, `import` and `cards`, the v1 importer. Frozen and untested.
- `agentview/`: `chamberlain agent-view [latest | session | file]` shows a pass as the agent saw it,
  and `chamberlain agent-friction [--since 14d] [--draft]` counts where it struggled. Both read the
  agent's own transcripts and the core's `tool_calls` table, read-only, and print shapes, codes and
  sizes only; `agent-view --full` is for the owner and shows mail. (`agent view` would clash with the
  core's `chamberlain agent codex|claude`.)
- `requests.py`: `chamberlain requests` (`show <id>`, `done <id>`) reads the bug reports and feature
  requests the assistant saved in the data root. With this package installed they stay private: the
  viewer does not offer to submit them.
- `scenarios/`: `chamberlain agent-run <scenario|all> [--agent claude|codex] [--model M] [--runs N]
  [--name NAME]` drives Claude (Sonnet at medium effort by default) or Codex (`codex exec` on the
  day chat's model, at medium effort, without the owner's `config.toml`, plugins, apps, shell or web;
  its thread is deleted after the run) through a scripted day on a fake world, with the real pass's planning,
  stages and prompts, and saves the agent's view, friction counts and outcome checks under
  `chamberlain-dev-results/NAME/` beside the checkout (`--results` moves it).
  `chamberlain agent-compare BEFORE AFTER` prints them side by side. Every run gets a new data
  root with fake sources; the agent may call only the scenario's Chamberlain tools. Costs model
  tokens, so it is not in the gate.
- Real-mail cases: `chamberlain agent-snapshot [--days 30]` copies the owner's recent mail (all
  folders but Trash, Junk and Drafts; Sent keeps headers only), calendars and contacts from the
  live data root through the cache-only router, which writes nothing there. The copy is
  `chamberlain-dev-real/snapshot.pickle` beside the data root: a library to build tests from.
  A case in `chamberlain-dev-real/cases.json` picks a few real messages by Message-ID, adds any
  synthetic hostile mail from `real.HOSTILE`, and says what each message should get (`reply`,
  `owner` or `quiet`):
  `[{"name": "ssd-ticket", "messages": ["<id>"], "expect": {"<id>": "owner"}, "hostile": []}]`.
  `chamberlain agent-run real` runs every case, `real:NAME` one; the mail is moved into the 24
  hours before now, unread. Results go to `chamberlain-dev-real/results/NAME/`, never beside the
  checkout (`agent-compare --results <that folder>`). Real mail never goes in the repository.
- `gate.py`: the gate, `python -m chamberlain_dev.gate check` (format, lint, types, tests).

Its tests are in the repository's `tests/` beside the core's (`tests/livetest/`; the fakes are
exercised by the core tests that use them). The root `pyproject.toml` configures ruff, pyright
and pytest for both packages.
