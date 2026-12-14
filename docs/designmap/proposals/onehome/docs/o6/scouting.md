# Scouting: what the function-level tools found (14 Dec 2026)

The same tools as panelphysolve's one-home check, adapted to Chamberlain and run in WSL on a copy
of commit `9af8349`:
- **Serena's language server:** who refers to each of the 2,846 top-level functions, classes
  and methods; 7,704 edges, 0 errors.
- **Grimp:** imports between modules, including imports inside functions.
- **Semgrep:** the house rules in `docs/design.md`.
- **jscpd:** token clones.
- **A plain `ast` pass:** SQL homes, functions equal after renaming, and repeated helper names.

## Findings, worst first

1. **The tick probably flashes console windows.**
   - The hourly tick runs without a console (`pythonw`, hidden task).
   - On it, `ensure_thunderbird` asks `connectors/thunderbird/update.py` whether Thunderbird is
     running, with `tasklist`, and may start it. The update check in `runs/updates.py` runs
     `git ls-remote`. None of these launches passes `procflags.NO_WINDOW`.
   - The native host's `icacls` call runs under Thunderbird, also without a console.
   - 13 of the 16 unflagged launches are interactive commands or non-Windows branches, where this
     is harmless.
   - No flash is reported in `docs/`; watching one tick will confirm it.
2. **The 12-package import knot is a labelling problem, not looping code.**
   - Between modules there is one cycle, inside writes: `core`, `held`, `outside` and `resend`.
     It is the engine split into files that take the engine as an argument. It is harmless.
   - Every other module-level import points one way.
   - The package knot exists because some packages hold both low-level stores and high-level
     entry points:
     - `app` holds the shared `context` and also the wiring that imports every feature.
     - `attention` holds its store and also the tick.
     - `runs` holds stores, passes and the digest.
   - Simulated moves:

     | Move | Package cycles |
     | --- | --- |
     | today | 12 and 2 |
     | drop the four imports named earlier | 10 and 2 (mostly cosmetic) |
     | put `app/wiring.py`, `connections/build.py` and `connections/app.py` in one top package | 7, 2, 2 and 2 |
     | also stop `connectors/caldav/setup.py` importing `connections.load` | 7, 2 and 2 |

   - The 7 (attention, memory, review, runs, safety, writes and the context) depend on each other
     in both directions through many modules. No single move shrinks them, and untangling them
     would be a rewrite with no gain for the owner.
3. **Dead code.** Four functions nothing calls (Serena and grep agree):
   - `attention/repo.py::pending_mail`
   - `memory/repo.py::actions_created_since`
   - `memory/repo.py::open_cards`
   - `runs/repo.py::latest_run_for_schedule`

   Serena also flags about 35 pydantic validators, which are false positives.
4. **The connector layer has one breach.** `connectors/caldav/setup.py` imports
   `connections.load` to write the profile. Every other connector import is to connectors,
   domain, schema, ports or `dataroot`. WhatsApp's connector should land in a clean layer.
5. **SQL homes.** No package *writes* a table another package owns. 16 modules outside a
   `repo.py` hold about 40 SQL statements. Cross-package *reads* exist, for example the report
   reading cards, actions and sources. These are kept on purpose: reading by SQL avoids an
   import, and a cycle.

## Looked at and not proposed

- **Copy-paste:** 54 token clones. 16 are only import lists. None of the rest is over 13 lines.
  The CalDAV and Google calendar look-alikes already share their helpers, and the
  `ports/sync.py` clone is a protocol signature. There are no functions equal after renaming.
- **Repeated helper names** (`_send`, `_run`, `_item`): different code with common names.
- **Functions used only by another package:** almost all are a feature's own API called by its
  entry layer. For example, `runs` is called by the viewer, and the viewer's approval
  routes are in `safety/approvals.py`, where `docs/safety.md` puts them.
- **Functions used only by tests or the dev importer:** small helpers kept with their tables.
- **Big functions** (`memory/handlers.py::card`, 123 lines; `attention/work.py::next_step`,
  100): size alone is not a fault.
- **Other house rules:**
  - the clock rule holds (only `ports/clock.py` reads the time);
  - `sqlite3.connect` appears only in `store/`, the backups and the Owl freshness reader;
  - environment reads are in entry points.
