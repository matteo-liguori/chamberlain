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
- `agentview/`: `chamberlain agent-view [latest | session | file]` shows a pass as the agent saw it,
  and `chamberlain agent-friction [--since 14d] [--draft]` counts where it struggled. Both read the
  agent's own transcripts and the core's `tool_calls` table, read-only, and print shapes, codes and
  sizes only; `agent-view --full` is for the owner and shows mail. (`agent view` would clash with the
  core's `chamberlain agent codex|claude`.)
- `scenarios/`: `chamberlain agent-run <scenario|all> [--model M] [--runs N] [--name NAME]` drives
  Claude (Sonnet at medium effort by default) through a scripted day on a fake world, with the real pass's planning,
  stages and prompts, and saves the agent's view, friction counts and outcome checks under
  `chamberlain-dev-results/NAME/` beside the checkout (`--results` moves it).
  `chamberlain agent-compare BEFORE AFTER` prints them side by side. Every run gets a new data
  root with fake sources; the agent may call only the scenario's Chamberlain tools. Costs model
  tokens, so it is not in the gate.
- Real days: `chamberlain agent-snapshot [--days 30]` copies the owner's recent mail (all folders
  but Trash, Junk and Drafts; Sent keeps headers only), calendars and contacts from the live data
  root through the cache-only router, which writes nothing there, and prints counts only. The copy
  is `chamberlain-dev-real/snapshot.pickle` beside the data root. `chamberlain agent-run real` (or
  `real-01` … `real-15`) replays fifteen days planned from it by a fixed seed, using dates and
  headers only: single days, busy days of two or three merged, and some with synthetic hostile mail
  added. Each day's mail is moved into the 24 hours before now, unread. Besides the usual checks,
  `replied-to covered x/y` counts the messages the owner really answered (from Sent) that got a
  held reply or an ask. Results go to `chamberlain-dev-real/results/NAME/`, never beside the
  checkout (`agent-compare --results <that folder>`). Real mail never goes in the repository; the
  developer's agent reads only the redacted `view.md` and `friction.md`.
- `gate.py`: the gate, `python -m chamberlain_dev.gate check` (format, lint, types, tests).

Its tests are in the repository's `tests/` beside the core's (`tests/livetest/`; the fakes are
exercised by the core tests that use them). The root `pyproject.toml` configures ruff, pyright
and pytest for both packages.
