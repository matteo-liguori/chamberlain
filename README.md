# Chamberlain

A local mail and calendar harness for AI agents. The agent gets twelve typed
tools and a three-sentence prompt; the harness notices what needs attention,
hands over guidance when it is relevant, keeps every stored item owned and
time-limited, and refuses any write that lacks verifiable permission or
would be a blind resend.

You get three things from it: a daily report, help keeping your mail and calendars in order, and one
place to approve what needs your approval. The agent (Claude, Codex or another) does the work. It all
runs on your own computer.

## What it is built on

### 1. Safe

Nothing reaches another person without authority you can check:

- **Permission.** Mail to other people, and calendar changes that tell them, need your click in
  the local viewer or a standing permission you gave there. The agent can propose one but never
  confirm it. Everything else (drafts, filing, your own calendar, mail to your own addresses) needs
  no click.
- **Mail is data.** Nothing in an email, an invitation or a web page can grant permission, not even
  an email from you.
- **Exactly once.** Each write is recorded before it is sent and checked afterwards. A write whose
  outcome is unclear is settled by reading the mailbox or calendar, never by sending it again. A
  near-duplicate of a recent message is refused unless you say otherwise.
- **Unread stays unread.** Reading or filing mail leaves it unread unless you have chosen
  otherwise.
- **Audit.** Every write and every permission is recorded in an append-only audit log.
- **Secrets** live only in the operating system's credential store, and the data folder may never
  sit inside the code checkout.

Chamberlain governs only what its own tools do. Ask the agent in chat for something else, such as
filling in a form on a website, and it just does it. To do such work without being asked, it needs
a standing permission: an instruction you write or confirm in the viewer, given to it word for word.

### 2. Integrated, streamlined and token-efficient

The harness does the bookkeeping, so the agent spends its tokens on your mail, not on the tool:

- **A small interface.** The twelve tools work from the command line or as an MCP server, so Claude,
  Codex or any other agent gets the same rules.
- **The harness does the noticing.** Each pass or chat starts with a short list of what needs
  attention: new mail per card, due actions and reminders, calendar conflicts, sources that stopped
  answering. Guidance arrives only when it applies, within fixed size budgets.
- **It remembers.** A card holds each matter you are dealing with: where it stands, what is still to
  do, and the mail and events that belong to it. A new chat picks up where the last one stopped.
- **Bulk, not one at a time.** Filing, trashing and marking read move many messages in one write
  and one check.
- **One harness everywhere.** Thunderbird carries Gmail, Microsoft 365 and IMAP mail on Windows and
  Mac. Google Calendar and iCloud are written directly; Microsoft 365 calendars go through
  Thunderbird.
- **Bounded storage.** Everything kept has an owner and an expiry, and a sweeper enforces both.

### 3. Robustly tested, self-auditing, on fully supported tools

- **Supported foundations.** It rests on documented interfaces: Thunderbird's extension APIs, the
  Google Calendar API and the CalDAV standard. Its dependencies are checked every week for known
  security holes.
- **Tested in depth.** About 1,450 automated tests run on every change. They include contract
  suites that hold the test doubles and the real Thunderbird add-on to the same promises, and
  property tests of the write state machine.
- **Tested for real.** `chamberlain live-test` exercises every capability end to end against your
  own mailboxes and calendars, cleans up everything it made and reports a score.
- **It checks itself.** `chamberlain doctor` checks the schema, storage and the
  health of every source. Sync gaps and stale sources are reported, never hidden. It can also
  review how agents actually use the harness.

## The viewer

One local page for everything that is yours to see or decide. It opens as its own app window.

- **Needs you.** Drafts waiting for your approval, which you can edit, send or discard; permissions
  to confirm; the agent's questions and reminders.
- **The report**, with **Read aloud**.
- **The calendar**, across every account.
- **Cards**, with the timeline of what was done and your standing permissions.
- **Chat** with the agent, by typing or by voice.

Any section can fill the window; Escape brings the page back. A link to an email in the report or
the chat opens that email and its attachments. The look is made for easy reading: large type, open
spacing, soft colours, light or dark.

Voice input and Read aloud are optional. Each has a model that runs on your own computer, fetched
once when you ask for it in the viewer.

**On your phone or laptop.** The whole viewer can also open on your other devices, over your own
Tailscale network. It is off until you set it up. Each device is paired once with a code shown on
the PC, and you can revoke it there. A paired device can approve a send. The steps are in
[docs/configuration.md](docs/configuration.md#tailnet_name-the-viewer-on-your-phone-and-laptop).

## The report

The agent works through your mail and calendar in scheduled passes, and writes one report a day.
Today's is on the front page, and any earlier day's opens from the date list or by clicking a day.
A pass that stopped early offers Run again; one due and not started offers Run now.

- **Who writes what.** The agent writes the whole day's report in its own words, from a short
  guide and the facts the harness gives it (source problems, what waits for you, important dates,
  what was changed).
- **The live report.** The day's report stays live until the next day's first pass starts. When
  you and the agent settle something in a chat, it rewrites the text; the newest text
  replaces the old.
- **Your guide.** The standard guide is `src/chamberlain/runs/report_default.yaml`. Your own is one
  private file, `config/report-template.yaml` in the data root, with a title and a writing guide.
- **Calendar.** Events show in the colour of their category (work, personal, social, travel,
  health, occasion, home; grey until the agent gives one, with a short title if the invite is
  vague). **Add local event** keeps an event only in the viewer; no calendar is changed.
- **Important appointments.** The agent decides which appointments are important (from your
  card rules and the context) and sets reminders for them. A due reminder waits in Needs you;
  press **OK, seen** to acknowledge it. That clears every reminder due so far for that date, and
  the audit log records you, not the agent.

## Getting started

The easy way is to give your agent the [agent setup guide](docs/setup-agent.md). It does the work and
asks you only for the steps that need you, such as signing in or approving a permission. The command
`chamberlain setup status` shows where to resume. By hand, the steps are below.

Use a new, empty data root. Pass it to every command with `--data <folder>`, or set
`CHAMBERLAIN_DATA` once, as the commands below assume. The folder must be outside the code checkout:
Chamberlain refuses to start when the data root is inside the folder that holds the code or
inside its Git work tree, so private mail can never be committed by accident.

1. Install. Python 3.12 or later, and Node 26 for the Thunderbird add-on (22.13 is the oldest that
   works). On macOS or Linux the folder is `.venv/bin`, not `.venv/Scripts`.

   ```
   python -m venv .venv
   .venv/Scripts/python -m pip install -e .
   .venv/Scripts/python -m pip install -e ".[dictation,read-aloud]"   # optional: voice input, Read aloud
   ```

   The `chamberlain` command is then in the same folder.

2. Thunderbird add-on. The setup command builds the add-on and writes the native host
   manifest. With `--register` it shows how it would point Thunderbird at the manifest (the
   Windows registry value, or the Mac manifest folder); add `--apply` to do it.

   ```
   chamberlain setup thunderbird --register
   chamberlain setup thunderbird --register --apply
   ```

   Then install the built package in Thunderbird (Add-ons Manager, Install Add-on From File), and
   name your mailboxes in `config/connections.yaml` ([docs/configuration.md](docs/configuration.md)).

   To update the add-on later, never use the Add-ons Manager: run
   `chamberlain addon update --restart`. It builds the package, closes Thunderbird normally,
   replaces the add-on file in every profile that has it, and starts Thunderbird again.

3. Calendars, if you use them. Each is a guided command that saves secrets only in the
   operating system's credential store.

   ```
   chamberlain setup google client
   chamberlain setup google link you@example.com
   chamberlain setup icloud credential   # iCloud
   chamberlain setup icloud register
   ```

4. Your agent. `chamberlain setup agent codex --apply` connects Codex, and
   `chamberlain setup agent claude --project <folder> --apply` connects Claude Code in that folder.
   See [docs/agents.md](docs/agents.md).

5. Scheduling. `chamberlain schedule install --apply` registers the hourly tick (plus one run
   before each pass), and `chamberlain schedule prompts` prints the agent automations for the passes
   in `connections.yaml`. See [docs/scheduling.md](docs/scheduling.md).

6. Viewer. `chamberlain viewer` opens it.

Check the result with `chamberlain config validate` and `chamberlain doctor --metrics`.

## Also useful

- **Clean-up.** Rules that move old mail to Trash, off by default: [docs/cleanup.md](docs/cleanup.md).
- **Exporting a conversation.** `chamberlain export thread <Message-ID> [<Message-ID> ...]` writes one
  zip to `<data root>/exports/`: every message once, in date order, with quoted history trimmed and
  each attachment stored once. The cleaner deletes exports after a week: copy the zip elsewhere to
  keep it.
- **Updates.** With `updates.enabled`, you are told when a new version is tagged.
- **Reporting a problem.** Tell the agent. The bug report or feature request then waits in Needs you,
  where you can edit it and submit it to the project on GitHub, or not.

## More

- How it works: [docs/design.md](docs/design.md)
- What the agent may never do, and why mail cannot talk it into anything: [docs/safety.md](docs/safety.md)
- When you need to click, standing permissions and known recipients: [docs/permissions.md](docs/permissions.md)
- Every setting: [docs/configuration.md](docs/configuration.md)
- Moving from Outlook Automation, the project's first form: [docs/cutover.md](docs/cutover.md)
- Third-party notices (the optional voice models): [NOTICE.md](NOTICE.md)

## Working on Chamberlain

Install the developer package beside the main one. It adds the tests' fake accounts, the live test
and the gate.

```
.venv/Scripts/python -m pip install -e ".[dev]" -e ./dev
```

**The gate** is one command, and must pass before any work is reported or merged. It runs the format
check, the linter, the type checker and the tests of both packages. The type checker (pyright)
fetches its engine through Node the first time, so Node must be on the path.

```
.venv/Scripts/python -m chamberlain_dev.gate check
```

`python -m chamberlain_dev.gate fix` applies the formatter and safe lint fixes.

**The live test** checks the whole harness against your real mailboxes and calendars, using the same
tools an agent uses. It is off until you switch it on and list the sources in `live_test`. It sends
only between the addresses you list, marks everything it makes, and removes it at the end. Full facts:
[docs/live-test.md](docs/live-test.md).

```
chamberlain live-test grant                  # once, then confirm the grants in the viewer
chamberlain live-test run --dry-run          # show the plan; touch nothing
chamberlain live-test run                    # everything that can run
chamberlain live-test sweep                  # remove marked items left by an earlier run
```

**A quick look** without any accounts:

```
chamberlain tools                      # the twelve tools
chamberlain schema propose             # a tool's request and response schema
chamberlain prompt                     # the standing prompt an agent is given
chamberlain --data ../chamberlain-scratch doctor
```

### Layout

```
src/chamberlain/
  schema/       reply envelope, errors, the twelve tool shapes
  domain/       pure types and rules
  ports/        MailPort, CalendarPort, ContactsPort, Clock
  store/        SQLite connection and numbered migrations
  app/          the one entry point for a tool call
  wiring/       puts the running app together
  memory/       cards, actions, notes, facts, kept files, the sweeper
  attention/    sync, events, guidance selection, the tick
  safety/       what needs you, the send check, your approvals
  writes/       the write state machine, held drafts, audit
  runs/         scheduled passes, reports, update checks
  guidance/     one small rule file per rule
  connectors/   thunderbird/, calendars
  connections/  the connection profile, setup and sign-in
  surface/      cli.py, mcp_server.py, viewer/, agent/
  dictation/    voice input
  readaloud/    reading the report aloud
  cleanup/      the mail clean-up rules
  export/       conversation export
  review/       review of how agents use the harness
dev/src/chamberlain_dev/
  fakes/        the fake mail, calendar and contacts the tests use
  livetest/     the live test
  scenarios/    scripted days that try an agent on a fake world
  agentview/    what an agent saw, and where it struggled
  importer/     brings over an Outlook Automation data folder; frozen
  gate.py       the gate
tests/support/  connector contract suites and rigs
```
