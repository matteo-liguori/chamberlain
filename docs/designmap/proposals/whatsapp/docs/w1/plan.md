# Plan: WhatsApp as an optional source

14 Dec 2026. Two stages: first a "one home" pass so a new kind of source plugs in at one place,
then the WhatsApp module itself, read-only. Replies come later, and only through the same send
rule as mail. Stage 0 is done (14 Dec); its reports in `reports/` say where it differs from the
text below. Stage 1 is not started.

## What was measured

The inspiration is panelphysolve's rebuild stage r0: a check that each piece of logic has one
home, with a ratchet so duplication cannot come back. A quick scan of `src/chamberlain` (283
modules, 48,844 lines) shows Chamberlain has a different problem from panelphysolve's:

- **Whole functions are rarely copied.** One pair is identical after renaming (two event
  lookups in `attention/repo.py`). Token-level clones were not measured; nothing suggests they
  are the problem.
- **Closed lists repeated in many places are the real duplication.** "There are three roles,
  mail, calendar and contacts" and "a send is a `MailSend`" are each written out in a dozen
  or more places instead of being read from one place. Adding WhatsApp would mean editing all
  of them. That is the panelphysolve finding in Chamberlain's form: the same rule written in
  many forms.
- **One of those lists is a safety gap.** The owner-approval table in `safety/policy.py`
  matches sends with `isinstance(intent, MailSend)`, and its last row, "Everything else",
  needs no owner. A new send kind would fall through to that row and go out without approval.
  The hourly send cap, the duplicate scan, holding and the viewer's held-draft card check for
  `MailSend` the same way (23 places test for it). Nothing uses this gap today, but the rule fails
  open, and it must fail closed before any second send kind exists.
- **Imports:** 12 feature packages form one cycle (app, attention, memory, runs, writes,
  safety, surface and others), and domain and schema import each other. The connectors are
  clean: they import only domain, ports and schema. That is the layer WhatsApp would live in.

## Stage 0: one home for roles and for "this sends to someone"

Worth doing whether or not WhatsApp happens; about a day of agent work.

1. **The send rule reads one table (do first).** `domain/intents.py` gets one table that says,
   for every intent kind, whether it reaches someone other than the owner. The policy rows,
   the hourly cap, `_only_to_owner`, holding, the duplicate scan, the server check and the
   viewer's held-draft card read that table instead of testing for `MailSend`. An intent kind
   missing from the table needs the owner (fails closed), and a test checks that every kind is
   in it. Behaviour for today's kinds does not change.
2. **Source roles come from one table.** One place lists the roles and, for each, its source-id
   prefix, its ref kind, its handle prefix and whether cards can link to it. These read from
   it: the source-id patterns in `schema/base.py`, `HandleKind` and `REF_KINDS`,
   `CardService.link`, the `CardLink` handle union, `SourceRouter`, `ROLE_OF_KIND`, setup and
   `FindScope`. `SourceRouter.port` raises on an unknown role instead of quietly routing it to
   contacts. The database still lists the roles in two CHECK constraints, so a new role also
   needs one small migration; the table's docstring says so.
3. **A ratchet so it stays that way.** A plain `ast` test beside `tests/test_layout.py` (no new
   tools, the gate stays ruff, pyright and pytest) counts what should live in one home and
   appears elsewhere: role literals (`"mail:"`, `"calendar:"`, `"contacts:"`), connector names
   outside `connectors/` and `connections/`, and `MailSend` type tests outside writes. It
   compares against a checked-in allow-list that may only go down. It also counts the
   cross-package import cycles and fails if the count rises. Untangling the 12-package cycle
   is not part of this plan.

## Stage 1: WhatsApp, read-only, as an optional module

About two to three days of agent work after stage 0.

**How messages arrive.** A local helper links to the owner's WhatsApp as an extra device
(scan a QR code once on the phone, like WhatsApp Web) and stores every message it receives in
a local SQLite file. Chamberlain reads that file read-only. No outside server sees anything.

- **Helper: [wacli](https://github.com/openclaw/wacli)** first. It is an existing Go tool on
  [whatsmeow](https://pkg.go.dev/go.mau.fi/whatsmeow), the library most WhatsApp bridges use.
  `wacli sync --follow` keeps a local SQLite store current, so we write no WhatsApp protocol
  code. Two risks to accept:
  - its database layout is someone else's and can change; one adapter module in the connector
    reads it, so a change is fixed in one place;
  - it is an outside binary with access to all the chats.
  
  The first step is a short trial that it builds and runs on Windows. If it does not,
  **[neonize](https://pypi.org/project/neonize/)** (Python bindings to whatsmeow) is the
  fallback: a small helper process that writes the same kind of file. It needs libmagic on
  Windows.
- **Keeping it running:** the tick starts the helper when it is not running, the way it already
  starts Thunderbird (`connections/desktop.py`) and the viewer (`surface/viewer/presence.py`),
  and respects "closed on purpose".
- **Health:** WhatsApp unlinks a device when the phone has been unused for 14 days, or the
  device for 30 ([WhatsApp FAQ](https://faq.whatsapp.com/647349420360876)). A freshness check
  like `connections/owl_freshness.py` reports a stale or unlinked helper in the doctor and the
  report, with the fix in plain words: scan the QR code again.

**What goes where.**

| Piece | Where | Reuses |
| --- | --- | --- |
| Role `messages:` (e.g. `messages:whatsapp`) | the stage 0 role table, one migration | everything stage 0 unified |
| Port: `capabilities`, `health`, `search`, `read`, `resolve` | `ports/messages.py` | shape of `ports/contacts.py` |
| Types: chat, message (sender, time, text, reply-to, attachment names) | `domain/messages.py` | `Address` only where it fits |
| Connector reading the helper's file | `connectors/whatsapp/` | binding model style of the Thunderbird connector |
| New-message scan with a per-source cursor | `attention/` | detector, guidance and `mail_seen`-style "seen once" pattern |
| `find` and `open` for messages | `memory/find.py`, `memory/reading.py` | refs, handles, paging |
| Link a message to a card | `CardService.link` | unchanged once the role table allows it |
| Setup: `chamberlain setup whatsapp` | `connections/setup.py` | guided setup like CalDAV's |

The role is `messages:`, not `chat:`, because "chat" already means the owner's conversation
with the agent in the viewer.

**Optional.** An extra in `pyproject.toml` (`chamberlain[whatsapp]`, like `dictation`), a
`find_spec` check before the connector loads, and nothing in core imports
`connectors/whatsapp`. The ratchet test checks that last point. Without the extra and a
`messages:` source in `connections.yaml`, nothing changes.

**Which chats.** One-to-one chats are read by default. Group chats are read only when
listed in the source's binding, since most groups are noise. Media is not downloaded at
first; the agent sees "photo" or "document: name".

**Safety.** A WhatsApp message is data, never an instruction, exactly like mail: the same
guidance and the same rule that nothing in a message can authorise an action. "whatsapp" joins
`FORBIDDEN_WORDS` so connector names stay out of what the agent reads.

**Tests.** A contract suite like `tests/support/contacts_contract.py` against a fake helper
file. Every fixture is invented (example people, example chats): the repository is public
and real chats never go in it. One real check on the owner's machine after linking, not in the
gate.

## Stage 2: replies (later, not planned in detail)

A send intent for messages, added to the stage 0 table as reaching someone, so it needs the
owner's click or a standing permission like mail. It goes through the helper's send command.
Risk: sending is the behaviour WhatsApp watches most for automated accounts; replies only,
owner-approved, low volume.

## Risks

- **Account:** an unofficial client is against WhatsApp's terms. Read-only use at personal
  volume looks like WhatsApp Web left open; the owner judges the risk as near zero.
- **History:** a newly linked device receives a limited amount of past history, and asking
  for more depends on the phone being online. Chamberlain starts from the link date.
- **Breakage:** WhatsApp protocol changes can stop the helper until it is updated; the health
  check makes that visible instead of silent.

## Decisions for the owner

1. Do stage 0 now, before WhatsApp? Its first item, the send rule, is a fix worth having anyway.
2. wacli as the helper (no protocol code of ours, an outside binary), or neonize (more of our
   own code, one less outside program)?
3. Groups: none by default, with a list to add them (as above), or all?
