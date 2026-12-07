# 05 Grants, confirmation and audit

Binding for the writes track; read by attention (events) and the viewer.
Code: `src/chamberlain/domain/grants.py`, `src/chamberlain/writes/`.

## Kinds

| Kind | Binds | Uses |
| --- | --- | --- |
| `one_off` | One exact intent, by `content_sha256 == intent_sha256`. | 1 |
| `standing` | A `StandingScope` and its limits. | Many, within limits |

`StandingScope`: `source`, `intent_kinds[]`, `recipients[]` (exact
addresses) or `recipient_domains[]`, `folders[]`, `calendar?`,
`allow_mark_read`, `allow_repeat`, `card?` (bind to one card), `max_per_day`,
`title` (80), `summary` (300); `sources?` (G-26); `where?` and `categories?` (G-25).

- **G-1** A standing scope MUST name a source and at least one intent kind.
  A standing scope for `mail.send` MUST name recipients or domains and a
  `max_per_day`. There is no wildcard scope.

## Lifecycle

```
proposed -> active -> spent        (one_off, its operation confirmed)
    |          |----> revoked      (user, or agent via forget)
    |          |----> expired      (expires_at passed)
    |          '----> suspended -> active   (review overdue; user keeps it)
    |-> declined   (user said no)
    '-> lapsed     (proposal not answered in 7 days)
```

- **G-2** **Grants are never deleted by use, revocation or expiry.** These
  are status changes with a timestamp and an audit row. A terminal grant is
  compacted after 90 days (scope and content replaced by title, kind, hashes
  and times) and the compact row leaves only with its audit window (M-3).
- **G-3** A grant's `kind`, `scope`, `content_sha256`, `granted_at`,
  `expires_at` and `review_at` are immutable once `active`, except for the
  standing timers controlled by G-6 and G-7. Changing authority means a new
  grant, proposed and confirmed afresh, with `supersedes` pointing at the old
  one, which becomes `revoked`. No tool and no agent call can edit authority.
- **G-4** `spent` and every other terminal state are final. A spent one-off
  cannot be reactivated.
- **G-5** A one-off grant expires 7 days after activation unless the
  confirmation set an earlier time. With monthly reviews, a standing grant
  expires at most 365 days after `granted_at`.
- **G-6** `grants.review` is `monthly` by default. Review is on the anniversary
  of `granted_at`, in the configured zone, clamped for short months and stable
  across daylight-saving changes. Imported wording remains inert and needs a
  fresh confirmation. With `off`, a confirmed active standing grant has no
  review, suspension timer or expiry. Maintenance clears the two timers and
  records an audit entry. Suspended and terminal authority stays unavailable.
  Returning to `monthly` sets the next anniversary. An earlier expiry
  applies again if the grant had one, otherwise the 365-day cap applies
  from the original confirmation. An already passed expiry ends the grant.
- **G-7** Reading, listing or using a grant never renews it or moves its
  review date. Only the user's "keep" in the viewer advances `review_at` to
  the next anniversary in monthly mode, except for changes under G-6.
- **G-8** In monthly mode, when `review_at` passes, attention raises `grant.review_due`.
  14 days later an unreviewed standing grant becomes `suspended` and
  authorises nothing until kept. An expired grant still shows as needing
  review; it is never silently reported as available.
- **G-9** A grant bound to a card (`card` set) is revoked when that card
  closes. A grant with no card survives any card's closure.
- **G-10** A grant in use is protected: while any operation that reserved
  it is non-terminal, the grant row and its content are never compacted, and
  expiry of the grant does not release the operation (it stays `uncertain`
  until reconciled).

## What frees a grant

| Operation outcome | One-off grant | Standing grant counter |
| --- | --- | --- |
| `confirmed`, `agent_reported` | `spent` | use counted |
| `failed_clean`, `confirmed_absent`, `cancelled` | stays `active` | use released |
| `superseded` (a missing send, sent again) | held for the resend | use passes to the resend |
| `uncertain`, `reconciling`, `dispatched`, `abandoned` | held; unusable | use counted |

- **G-11** Usage is derived from `operations`, not stored as a counter that
  can drift: reserved or spent uses are operations under the grant in any
  state except `failed_clean`, `confirmed_absent`, `cancelled`, `superseded`. A resend (04-writes.md
  W-38) is authorised by the original's grant without new evidence; its use replaces the original's.

## Who may activate a grant

This table is generated from `src/chamberlain/domain/permissions.py` (the one place that
holds it; a test keeps this text in step). The first row that fits wins; read top to bottom.

<!-- permission-table -->
| When | What it takes |
| --- | --- |
| Any standing permission | Your click in the viewer |
| Sending mail to anyone you have not written to before | Your click in the viewer |
| Creating or changing an event that invites a new address (not one of yours, not already a guest of the event, not someone you have written to) | Your click in the viewer |
| Sending mail only to people you have written to | Your word in chat (setting `grants.send_known`, may ask for a click) |
| Acting outside Chamberlain's tools for you: a form, a portal, a website (never a password, a payment or accepting terms) | Your word in chat (setting `grants.other`, may ask for a click) |
| Everything else: drafts, filing, trash, mark read, other calendar writes | Your word in chat (setting `grants.other`, may ask for a click) |

| A standing permission for | May cover |
| --- | --- |
| `mail.send` | Exact addresses or whole domains, and a daily limit |
| `calendar.create`, `calendar.respond` | Exact addresses only, never a domain |
| `calendar.update`, `calendar.delete` | Never covered |
| `mail.move`, `mail.trash` | Named folders |
| `outside.action` | One place and the kinds of action named; never a password, payment or terms |
| `mail.mark_read`, `mail.draft_save`, `mail.draft_update`, `mail.draft_discard` | The account and the kind of write |

One standing permission can cover several calendars, or several mailboxes, with one click. Entering a password, paying and accepting terms are never allowed, whatever is granted.
<!-- /permission-table -->

- **G-12a** The owner's word in
  chat is enough for any calendar write. The viewer is needed only to invite a new address: one
  that is not an owner address (the address of any configured source, or in
  `authorised_senders.owner`) and not a known recipient of any source. It is the same reason as mail
  to a stranger: event text would leave for an address nobody chose before. Addresses already on
  the stored event do not count as new, so updates, cancellations and answers to invitations need
  no click. A standing grant covers `calendar.create` and `calendar.respond` only when every
  address is in its exact `recipients` (`recipient_domains` never count), and never covers an update
  or delete.
- **G-12** Config may tighten any row to `human_confirmation`. It MUST NOT
  loosen a mandatory row; a config that tries is `config.invalid`.
- **G-13** `agent_evidence`: the agent calls `propose` with the operation
  and an `evd_` handle recording the user's words. The grant becomes
  `active` with `confirmed_via: agent_evidence` and that evidence gains the
  grant as an owner. The evidence MUST have been created in the same session
  and MUST NOT be `content` from a remote source.
- **G-13a** (owner decision 2026-11-24) Evidence with an `instruction:` ref
  (an authenticated email, T-10a) also satisfies G-13 for an `agent_evidence`
  action: from the owner's own address for any kind; from another listed
  sender only for the intent kinds in that sender's `scope` (`ask_only`
  covers none). It never satisfies `human_confirmation`, and it must be at
  most 7 days old when `keep` accepts it.
- **G-14** `human_confirmation`: only the confirmation channel below can
  activate. `propose` with `approval_evidence` on such a grant fails with
  `grant.human_confirmation_required`; its `fix` tells the agent to ask the
  user to open the viewer. The viewer URL in that text carries no token.
- **G-15** (amended by owner decision 2026-11-24) A recipient is known for a
  source when (a) a human-confirmed grant naming it was activated
  (`origin: confirmed-grant`), (b) it appears as To or Cc on a message in
  that source's Sent folder, read through the connector by
  `chamberlain recipients seed` or the importer (`origin: sent-history`), or
  (c) it is the source's own mailbox address, which counts without a row.
  Receiving mail from an address, or the agent sending to it under
  `agent_evidence`, does not make it known. Seeding is read-only and
  never touches grants.

## Send limits

- **G-16** The engine refuses `mail.send` beyond 200 per source in the last
  hour, counted from dispatched operations. A send exclusively to the owner's
  own addresses is exempt from this hourly cap; any other recipient makes it
  subject to the cap. A standing grant's `max_per_day` also applies; its
  continued use remains an open owner decision. Code `grant.limit_reached`.
  Limits are checked in `authorise`, inside the reserving transaction.

## Confirmation channel (the viewer endpoint)

The writes module provides this endpoint; the viewer serves it.

- **G-17** Served by `chamberlain viewer` on `127.0.0.1` only, on a random
  port (a viewer replacing itself after an update keeps its port, 07 A-41), never on a routable address. Every request MUST carry the viewer
  token in the `X-Chamberlain-Token` header and, for state-changing
  requests, an `Origin` equal to the viewer's own origin. Requests failing
  either check get 403 and an audit row.
- **G-18** The token is created at viewer start, kept in memory and in a
  user-only file under the data root's `run/` folder, and MUST NOT be
  returned by any tool, written to any reply, log line or artifact, or
  accepted as a tool argument. No tool or CLI command activates, keeps or
  edits a grant. One exception to a new token per start: a viewer replacing
  itself after an update (07 A-41, `viewer --resume-token`) reuses the token
  in that file, after checking it is the file the viewer wrote, so the open
  window keeps working; the token is read from the file, never from an
  argument. The other exception is intended: `chamberlain viewer --print-url` (the default under
  Claude Code) prints the one tokened address to the agent that runs it, so the agent's own
  browser pane can open the viewer (`docs/scheduling.md`); no other command or tool does.
  This raises the bar against a manipulated agent; it is not
  a sandbox, and the contract says so in `doctor`.
- **G-19** Endpoints (JSON):

  | Method and path | Effect |
  | --- | --- |
  | `GET /api/grants?state=` | List grants (handle, kind, state, title, times). |
  | `GET /api/grants/{handle}` | Exactly what would be authorised: for a one-off, the full rendered intent (recipients, subject, body, attachment names and hashes); for standing, the scope and limits; plus `content_sha256`. |
  | `POST /api/grants/{handle}/confirm` | Body `{content_sha256, expires_at?}`. Activates only if the hash equals the stored one (what the person saw is what is granted); otherwise 409. A one-off `mail.send` is then sent at once and the reply carries `send` (W-49). |
  | `POST /api/grants/{handle}/decline` | `proposed -> declined`. |
  | `POST /api/grants/{handle}/revoke` | `active|suspended -> revoked`. |
  | `POST /api/grants/{handle}/keep` | Review: advances `review_at` (G-7). |

  Every state change writes an audit row with actor `human:viewer`. The
  permission tidy card resolves with `POST /api/permission-tidy/{action}/remove`
  or `POST /api/permission-tidy/{action}/keep`, behind the same viewer checks.

## Voice input (viewer chat box)

- **G-23** The chat box can take dictation. `GET /api/dictation` returns the speech engine's
  status (`runtime`, `model`, `progress`, `size_bytes`, `name`, `source`, `device`, `message`,
  plus `available`; `available: false` with a message when voice input on this computer is not
  installed). `POST /api/dictation/download` (JSON body) starts the one-time model download and
  returns the status; the owner's click on "Download" is the consent. `POST
  /api/dictation/transcribe` takes a 16 kHz mono 16-bit WAV as `audio/wav` (the only POST that is
  not JSON) and returns `{text, device, seconds}`; a body declared larger than
  `chamberlain.dictation.MAX_WAV_BYTES` is refused with 413 before any of it is read, a body that
  is not a WAV with 415 or 400. All three keep the G-17 checks. Transcription runs on its own
  thread, so reports and chat polling keep answering; it never touches the store. Dictated text
  only fills the message box: it is never sent without the owner's own Send or Ctrl+Enter. The
  page can alternatively use the browser's online speech recognition (audio then goes to the
  browser's vendor, which the choice dialog says); the choice is kept in the browser's
  `localStorage`. No audio is stored by the viewer.

## Audit log

- **G-20** `audit_log` is append-only. Each row: `seq`, `at`, `actor`
  (`agent:<session>`, `human:viewer`, `system:tick`, `system:import`),
  `kind` (`tool.call`, `grant.*`, `operation.*`, `sweep`, `import`,
  `confirm.rejected`), `subject` (handle), `summary` (harness text, 240),
  `payload_sha256`, `prev_hash`, `hash`, where `hash = sha256(prev_hash +
  canonical row)`. No code path updates or deletes a row inside the
  retention window.
- **G-21** The audit log stores hashes and handles, never mail bodies or
  recipient lists in clear. `doctor --check audit` verifies the chain and
  reports the first broken `seq`.
- **G-22** Rows older than the audit window (730 days) are removed by the
  sweeper in whole months, leaving a checkpoint row carrying the last
  removed hash so the remaining chain still verifies.
- **G-23** Every tool call writes one `tool.call` row (tool, session,
  request hash, `ok`, error code). Every grant and operation transition
  writes one row in the same transaction as the change.

## Read state (track f-import)

- **G-24** Mail stays unread unless the owner turned an option on in the profile
  (`read_state.filing_marks_read`, `read_state.reporting_marks_read`, both default off) AND a
  standing grant for that mailbox covers `mail.mark_read` with `allow_mark_read`. The option alone
  never authorises anything. When an option is on and the mailbox has no such grant, the harness
  proposes it once (actor `system:read_state`, `human_confirmation`; it never confirms it; a declined
  or revoked grant is not proposed again). With the grant, a filing move proposed with the option on
  marks the message read, and after a pass's report is kept the mail that pass triaged is marked read
  (04, W-43).

## Outside actions and several sources (track o-outside)

- **G-25** Outside actions (04, W-44 to W-47) use this same system. One action: the owner's word in
  chat, like any write that is not a standing permission or a stranger (G-12a). A standing permission
  is for a pattern, optionally bound to one card, and confirmed by one click in the viewer. Its scope has
  `intent_kinds = {outside.action}`, source `outside:owner`, a `card` (optional), a `where`, a set of
  `categories` and a `summary` in plain words saying what pattern of action is allowed and where. It
  covers an action only when the card (if the scope names one), the `where` (compared without case) and the category all fit;
  the free text of the action is not compared. It cannot be mixed with any other kind, has no
  recipients, folders or sources, and may carry `max_per_day`. With a card it ends when the card closes (G-9); without
  one it covers any matter and lasts until revoked or its review. Nothing grants entering a password, paying or accepting terms (W-45).
  Each use is an operation under the grant, so the grant page lists them.
- **G-26** One standing permission can cover several sources of the same role (several calendars, or
  several mailboxes), confirmed with one click. `sources` holds the whole set (two or more, one role);
  `source` is always its first member in sorted order, so the same set always gives the same scope and
  hash. Whoever proposes may give `source` and `sources` in either way; the harness fills in the rest.
  Every other rule of the scope (kinds, recipients, folders, limits) applies unchanged to each listed
  source, and an intent is matched by its own source. `max_per_day` counts the uses of all listed
  sources together. A scope with one source is exactly as before: the field is left out, so existing
  grants keep their scope, hash and meaning and need no change. When two grants cover an intent, the
  one with fewer kinds, then fewer recipients, then fewer sources, is used. `calendar` cannot be
  combined with `sources`. Revoking the grant ends it for every listed source.

- **G-27** Every 21 days, a quiet `grant.tidy_due` event offers one compact
  list of live standing grants and their uses from the preceding 21 days,
  counted from `operations` under G-11. Use the dispatch time if set, or the
  creation time for an undispatched reservation. The first tick starts the
  clock and a missed interval produces one current snapshot. The agent
  suggests removal only when useful, via `card add_action` with an exact
  `action_fields.permission_grant`. The harness creates a single open owner
  action per grant with a title taken from the grant. The viewer uses the
  stored handle for Remove (revoke and finish) or Keep (finish). Both
  outcomes are audited, and the action closes when the grant ends.
