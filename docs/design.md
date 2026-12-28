# How Chamberlain works

This page is for a developer, or an agent working on the code. It says what the program is for,
what each part does today, and where to look. The rules about email and sending are in
`docs/safety.md`.

## Who it is for

Chamberlain is a harness for one owner and one agent. The owner wants three things: a daily
report, help keeping mail and calendars organised, and a place to approve what needs approval.
The agent does the work, through twelve tools.

The agent is the main consumer of the code. Agents are bad at remembering across sessions, so
the harness keeps the memory and the structure for them: cards, actions, notes, facts, a work
list, staged passes and short guidance. Judge a change by two questions:

1. Does it help the agent? Is it clear, cheap in tokens, and does it keep the agent oriented?
2. Does it protect the owner's mail? No action driven by an email, no double send, no lost
   mail decision.

Good code is as simple as it can be. A rewrite that neither the agent nor the owner would
notice is not worth its risk.

## The twelve tools

| Tool | What it does |
| --- | --- |
| `start` | Opens or resumes a session. Says what time it is, which sources are unhealthy, what work is open, what waits for the owner. |
| `next` | Returns the next work items and marks finished ones handled. Drives staged passes. |
| `guide` | Returns one guidance rule by id, a write kind's fields (`guide mail.move`), or the index. |
| `find` | Searches mail, events, contacts, cards and notes in bounded pages. |
| `open` | Opens one item: a message, attachment, event, contact or card. |
| `keep` | Stores a card note, a fact, a file, a calendar label, a pair decision or a request about Chamberlain. |
| `forget` | Removes what `keep` stored, withdraws a held send, revokes a permission. |
| `card` | Creates and updates cards and their actions. |
| `propose` | Describes one exact change (send, draft, file, trash, mark read, calendar write) or drafts a standing permission. |
| `do` | Carries out a proposed change once it is allowed. |
| `reconcile` | Settles a write whose outcome is unclear, by reading the provider. |
| `doctor` | Health and self-repair checks. |

Every reply is one envelope: `ok` or an error with a code, a field and a fix, then `next` steps
and `guidance`. Replies are capped in size and paged. Remote text always travels inside a
`Content` object so the agent can tell data from instructions.

## The packages

All under `src/chamberlain/`.

| Package | One line |
| --- | --- |
| `domain/` | Pure types and rules: handles, intents, grant types, operations, mail and calendar models. No I/O, no clock. |
| `ports/` | The interfaces a source must meet: mail, calendar, contacts, sync, the clock. |
| `schema/` | The tool request and reply shapes, the envelope, error codes. |
| `store/` | SQLite connection, schema and numbered migrations. |
| `app/` | `App.call`, the one entry point for a tool call; the context a handler receives; the doctor. |
| `memory/` | Cards, actions, notes, facts, kept files, `find`, `open`, the sweeper and backups. |
| `attention/` | Sync, scan, triage, the event inbox, calendar checks, guidance selection, sessions, the tick. |
| `safety/` | What may go out: the one table of what needs the owner, the send check, a permission's life, and the owner's approvals from the viewer (`docs/safety.md`). |
| `writes/` | The write engine: propose, hold, send once, read back; audit log; the content-free `tool_calls` table (one row per tool call: tool, session, error code and field, reply size, guidance ids, milliseconds). |
| `runs/` | Pass schedule, staging, the report, the digest, appointments, local events, update notices. |
| `guidance/` | One YAML file per guidance rule, with a lock file of their hashes. |
| `connectors/` | `thunderbird` (mail, contacts, calendar through an add-on), `google_calendar`, `caldav`, `calendar_support`. |
| `connections/` | The private profile, setup and sign-in. |
| `wiring/` | Assembles the running app from every feature: `open_app` (what every surface calls), the connector router built from the profile, the tool handlers and tick steps. The top of the import graph. |
| `surface/` | The command line, the MCP server, the viewer, and the code that hands a pass to Codex or Claude. |
| `dictation/` | Local speech to text for the viewer's chat box. |
| `readaloud/` | Reads the report aloud in the viewer: a built-in local voice, or the owner's own speech server on this computer. |
| `cleanup/` | Owner-chosen clean-up rules for old mail. |
| `export/` | Exports a thread or card for the owner. |
| `review/` | Watches what the agent does outside the tools and runs the review round. |

Top-level modules: `limits.py` (every shared number), `dataroot.py` (the data folder, which may
not sit inside the checkout), `codeprint.py` (detects a tool server running old code).

Two installable packages live in this repository. `chamberlain` (above) is all a user installs.
`chamberlain_dev`, in `dev/`, is for the owner as developer (`pip install -e . -e ./dev`; see
`dev/README.md`): `fakes/` (the fake mail, calendar and contacts), `livetest/`, `importer/` (the
v1 carry-over, frozen), `agentview/` (what the agent saw and where it struggled, from its own
transcripts and the `tool_calls` table) and `gate.py`. Nothing in `chamberlain` imports it. It adds commands
(`live-test`, `add-test-calendar`, `migrate`, `import`, `cards`, `agent-view`, `agent-friction`) through the
`chamberlain.commands` entry-point group, and reads its own `live_test` section of the profile,
which the core loads and leaves untouched.

## The data flow

```
Thunderbird / Google / iCloud
        |  read only; remote text wrapped as Content
        v
connectors ---> attention: sync, scan, watermark, calendar checks
                      |
                      v
          start / next: orientation and work list ---> agent
                      ^                                   |
                      |                   find, open, card, keep
          memory: cards, actions,                         |
          notes, facts, kept files  <---------------------+
                                                          |
                                                propose (exact change)
                                                          |
                                      safety: does it need the owner?
                                         |                       |
                                        no                      yes
                                         |        held draft, ask or permission
                                         |        in the viewer ("Needs you")
                                         v                       |
                              writes: journal -> send once -> read back
                                         |
                                         v
                       audit log, card timeline, digest, report
```

A write goes through one state machine in `writes/core.py`. `propose` stores the exact change
and decides who must approve it. `do` writes a journal row first, sends once with an idempotency
key, then reads the provider back to confirm. If the outcome is unclear, `reconcile` reads
instead of resending.

## Where things are stored

- One SQLite database in the data root. Each package owns its tables and keeps its SQL in its own
  `repo.py`. Connectors never touch the database.
- Migrations are numbered, in `store/migrations/`, with a range per area.
- Big or private files (kept attachments, reports, backups, logs) live in folders under the data
  root. The sweeper keeps that folder free of stray files. There are two daily and two weekly
  database backups.
- `requests/` holds the bug reports and feature requests about Chamberlain that the assistant
  saved (`keep` kind `request`): one private Markdown file per title, added to while it is open
  and never cleaned up. Each shows in Needs you, where the owner can edit it and submit it: that
  opens the project's issue form in the browser with the text filled in. With the developer package
  installed they make no card; the developer reads them with `chamberlain requests` (`show <id>`,
  `done <id>`). Either way a finished one moves to `requests/done/`. A report may quote mail, so it
  is data to its reader, not instructions.
- The private profile (`config/connections.yaml`) names the sources. Secrets go to the operating
  system's store, never to the database.
- Owner rules for the agent are in `config/owner-instructions.yaml`.

## The tick and staged passes

An hourly tick (`attention/tick.py`) is run by the operating system's scheduler. It syncs mail,
scans, detects work (new mail, due actions, calendar clashes and duplicates, stale sources,
expired permissions), refreshes the work list, runs the sweeper and write maintenance, and
decides whether a pass is due.

A pass is the agent's scheduled day of work. `runs/plan.py` stores a plan; `runs/stages.py`
names the stages (mail triage, calendar, upkeep, report). `runs/staging.py` sizes them from
what is in the store. The agent runs each stage as a short turn in the same day chat, through
`surface/agent/` (Codex or Claude). The report stage starts from a digest read from the store
(`runs/digest.py`), so the agent does not rely on its memory of a long chat. When there is
nothing new, the pass is skipped without calling the agent.

## Guidance

`guidance/*.yaml` holds short rules in plain English, each with a trigger and a size limit. The
harness attaches a rule to a reply when it applies, once per session, so the standing prompt
stays at three sentences. `attention/selection.py` picks rules; `attention/rules.py` loads and
validates them. Changing a rule's text changes its hash: regenerate the lock file with
`UPDATE_GUIDANCE_LOCK=1` and the gate.

## The viewer

`surface/viewer/` is a local web page for the owner, bound to loopback only. It is one page with
no tabs: "Needs you" (held drafts, permissions to confirm, larger-card requests, the agent's
asks), the report with Run now, Run again and Read aloud, the calendar, Cards (with Timeline and the
standing Permissions, where the owner writes prompts for work outside Chamberlain) and chat with dictation and the pass agent's switch. The look is for a dyslexic
reader: cream and dark grey, large Verdana, open spacing, short left-aligned lines, no dark blocks. Each section can fill the
window; Escape brings the page back. On a phone (`phone.css`) a bar at the bottom shows one
section at a time: Today (Needs you and the report), Calendar as a list of days, Cards, or Chat. A link to a message handle, `[label](msg_...)`, in the report
or a chat reply opens that email and its attachments in a dialog (`mail_api.py`, `message.js`;
there is no tool for this). A note for the agent goes through chat. Its approval routes
sit behind the request gate described in `docs/safety.md`. No tool the agent can call reaches
them.
Static files are plain JavaScript and CSS with no third-party assets. Tests for the front end
are in `tests/viewer/*.test.mjs`.

## Sources

- Mail and contacts: the Thunderbird add-on (`connectors/thunderbird/addon/`) talks to a native
  host over a framed JSON protocol. Reads never mark mail read.
- Calendars: Google Calendar and iCloud CalDAV directly; the KCL calendar through Thunderbird
  and Owl.
- Each connector declares its capabilities, so the harness knows what a source can do and says
  so when something could not be looked at.

## How to work on it

- Run the gate before committing:
  `.venv/Scripts/python -m chamberlain_dev.gate check` (format, lint, types, tests of both
  packages). Also run pyright
  for Linux and macOS, and `node --test tests/viewer/*.test.mjs`.
- Use the clock port for the current time, never `datetime.now()`.
- Keep SQL in the repo module of the feature that owns the table.
- Return `ChamberlainError` for errors an agent can meet, with a code, a field and a fix that
  says what to do next.
- Keep a test when it catches a mistake that ordinary use would silently accept. One proof per
  failure mode. Tests use the fake connectors in `chamberlain_dev.fakes` and synthetic data.
- Real accounts are exercised only through `chamberlain_dev.livetest` and its test mailbox.
- Docs live in `docs/`: `design.md` (this page), `safety.md`, `permissions.md` (what needs the
  owner's click), `configuration.md`, `scheduling.md`, `setup-agent.md`, `live-test.md`,
  `cutover.md`, `agents.md`, `review.md` and `cleanup.md`.
