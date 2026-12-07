# 07 Attention system

Principle 1: the agent knows only that the harness exists and how to call
it; the harness notices what is relevant and hands over just enough guidance
at that moment. Binding for the attention track; read by all.
Code: `src/chamberlain/attention/`, rules in `src/chamberlain/guidance/`.

## Events

An event row: `handle`, `kind`, `subject` (a handle or source ID),
`dedupe_key`, `priority` (0 to 100), `summary` (harness text, 160),
`attrs_json` (small typed attributes that rule filters match, such as
`intent_kind`), `state`, `detected_at`, `delivered_at`, `delivered_to`
(session), `closed_at` (when it became handled or expired), `quiet_until`
(A-3).

Kinds (closed enumeration `EventKind`):

`mail.new_unmatched`, `action.due`, `reminder.due`,
`card.review_due`, `card.rotation_due`, `grant.needed`, `grant.review_due`, `grant.tidy_due`,
`operation.uncertain`, `send.missing`, `source.stale`, `source.sign_in_needed`,
`calendar.conflict`, `calendar.label_needed`, `user.note`, `owner.action_answered`,
`storage.over_budget`, `storage.orphans`, `update.available`, `schedule.pass_due`, `report.due`, `harness.review`.

States: `new -> delivered -> handled`, and `new | delivered -> expired`.

- **A-1b** `report.due` is the last item of a scheduled pass: the run is
  `running` (a scheduled session works it), no report is kept yet and the
  harness has stored the report outline. Its subject is the outline item (06,
  M-39), its priority is 5 so every other item comes first, it is never a
  notice, and it expires when that pass keeps a report. Opening the daily outline
  adds current facts and points to the shared report owner. The rule `report.write`
  rides with the item.
- **A-1c** `harness.review` (priority 4, below `report.due`, never a notice) is raised once per open
  review round (06, M-40); the discriminator is the round. It has no subject. Its next call is
  `open` of the item itself with `part: body`. The round ends when the agent marks the item handled,
  or lapses after 14 days.
- **A-1** `dedupe_key` is `kind + ":" + subject` plus, where one subject can
  have several distinct instances, a discriminator fixed per kind. A
  condition detected twice is one row: at most one non-terminal event exists
  per key (a unique partial index enforces it).
- **A-2** Events that stop being true expire by themselves: each tick, a
  non-terminal event whose detector no longer reports its key becomes
  `expired`. Delivery never makes an event go away; only `handled`
  (the agent listed it in `next.handled`) or `expired` does.
  A general `user.note` puts the owner's short text on the event and expires after seven days.
  A note left on a specific open card names that card and points to `open` of the event body.
  The note stays pending until the agent lists the event in `next.handled` or the owner
  withdraws it. Acknowledging the event and resolving its card note are one transaction.
- **A-3** A handled event whose condition is still true MUST NOT reappear
  until the condition has been false once, its kind's re-raise interval
  passes (`grant.review_due`: 7 days), or a new scheduled pass starts. `handled` only means
  the agent saw it. At each scheduled `start`, resumed or not, these kinds are offered again
  while their condition holds: `action.due`, `reminder.due`, `card.rotation_due`,
  `calendar.label_needed`, `card.review_due` (not the notes
  that tell the agent how the owner answered a card-limit request), `operation.uncertain`,
  `send.missing`, `grant.needed`, `owner.action_answered`, `storage.over_budget`,
  `storage.orphans`, `source.sign_in_needed`, `source.stale` and `calendar.conflict` (the
  last three at the next tick). For `action.due` and `reminder.due`, handling only
  acknowledges that the agent saw the alert. At each new scheduled pass, an open action on
  an open card is offered again when its deadline has passed and its snooze has ended or is
  unset, or when its snooze has ended ahead of its deadline. An important appointment
  reminder is offered only between its snooze time (or immediately if unset) and the
  appointment's start, exclusive. The owner acknowledges it in the viewer.
  Ordinary ticks and interactive sessions do not re-raise an acknowledged alert while it
  is still due. Finish the action with an outcome, or reschedule it and record why.
  When waiting on someone, keep the deadline, set a dated snooze for the check-in,
  and leave a short action note saying who must act and why. The alert identifies the
  action and opens its parent card with its title, goal, current position and open actions.
  `card.review_due` is raised for a card over its size cap (`over_cap`), for a card of the
  current rotation that still holds old-system notes (`context`), and for the owner's answer to
  a larger-limit request. Review dates raise nothing (M-44).
  For a mail batch, acknowledgement defers only the pending rows offered with it until the
  next new scheduled pass (A-21).
- **A-4** `source.sign_in_needed` cannot be marked handled by the agent; it closes only when the
  condition ends. `operation.uncertain` and `send.missing` can be handled. Handling only means seen: while the
  write stays unsettled they return at each new scheduled pass (A-3), so a stuck write is never
  silent. The first 24 hours stay the harness's business (owner ruling 2026-11-25).
- **A-4a** `send.missing` (priority 94) is raised for an uncertain mail send once the harness's
  24-hour look (04-writes.md W-37) found it missing (`reason: missing`) or waiting in the Outbox
  (`reason: outbox`); that send then no longer raises `operation.uncertain`. A change of answer is
  a new event (the discriminator is the result). Any other uncertain write with a stored request,
  and a send the look could not read, raises `operation.uncertain` (priority 95) only once it is
  more than 24 hours old; nothing is raised in the first day, and a write from the old harness
  (no stored request; closed at import) never. The next step for both is to read the write
  (`open`), and one short rule says what to do: look at the target, then record it as done,
  redo it from the original, or ask the owner when unsure.

## Detectors

```python
Detector = Callable[[DetectorInput], Iterable[EventDraft]]
```

- **A-5** A detector is a pure function of `DetectorInput` (read-only store
  queries, connector deltas already collected, `now`). It writes nothing and
  calls no connector. One detector per kind, registered in
  `attention/detectors/__init__.py`.
- **A-6** A tick: collect connector deltas (bounded, read-only, P-3), run
  all detectors, reconcile the inbox (A-1, A-2), run the sweeper (M-21), then
  write maintenance. Crashed-operation recovery (W-9) is an `always` step
  (`Context.tick_steps`, built with the app, never a module global): it runs on every call, even a skipped tick, and BEFORE
  detection, so a
  recovered operation raises `operation.uncertain` in the same call. The sweeper
  and `writes.maintenance.maintain` are `extra` steps run after the inbox is
  reconciled, at most once per interval; `app/wiring.py` installs all three. A
  tick runs at the start of every tool call and when the scheduler calls
  `chamberlain tick` (forced; exit status 10 when events wait and no session is
  active). A tick that ran less than `TICK_MIN_INTERVAL` (60 seconds) ago is
  skipped, except for the always-steps.
- **A-7** A tick MUST NOT fail a tool call. A detector or source that
  raises is logged, shows as a coverage gap or a `source.stale` event, and
  the tool proceeds.
- **A-8** Detectors read other tracks' tables as defined in `09-storage.md`
  and never write them.

### New mail (watermark and triage)

- **A-20** Each mail source has a covered-through watermark (`mail_watermarks`). Folders are
  synced first (A-24). A tick scans the whole mailbox, not only the inbox: every folder except Trash, Junk and Drafts
  (Outbox is not part of the mailbox). It starts a little before the watermark
  (`MAIL_REQUIRED_OVERLAP`, one hour, with one best-effort page back to `MAIL_OVERLAP`), takes
  any read state, and reads **oldest first in time slices**. A slice counts only when every
  page of it was read with no connector gap; only then does the frontier move. A slice that
  needs more pages than one tick may use, or that the connector says to narrow (`Gap.narrow`,
  the Thunderbird scan limit), is halved, down to one second, and the width is kept for the next
  tick. A big window therefore always advances. The watermark moves to the scan's start only
  when the whole window is done. A scan that cannot finish (page budget, connector gap, failure,
  stale health) keeps what it found, keeps its frontier, and raises `source.stale` naming the
  uncovered span (frontier to now). Mail read or filed on another device is still seen once. A
  source never watched starts `MAIL_BOOTSTRAP` back; `watching_since` records it, and that first
  look back is not a question (A-23). Known residue: mail whose Date header is older than the
  required overlap and that arrives after a scan.
- **A-21** A message is stored once per source, whatever folders hold copies of it
  (`mail_seen`, unique on `message_key`, the bare lower-cased Message-ID, else the locator).
  Gmail's All Mail copy, a message moved between folders and a label copy are one item. A row
  holds identity, time and suggested card; no sender or subject. Mail the owner sent (a copy in
  a Sent folder and none in the inbox, or sent from the source's own address) is `sent` and never
  counts as new mail. Only a copy in a Sent folder adds its recipients to the known recipients
  (`Control.learn_recipients`, origin `sent-history`, G-15): a From line that matches the
  owner is a header anyone can forge, so it never teaches a recipient. If it matches an open card (thread headers, or
  recipients that all point to one card) it is kept for one quiet, low-priority
  `mail.new_unmatched` line with reason `sent` ("N sent by you"), whose next call lists the
  Sent folder; otherwise it needs no triage. The detector raises one
  `mail.new_unmatched` event for each source and direction with pending work. Its advertised
  `find` lists only the pending messages for that source and direction. A decision is
  individual, recorded through `next.mail_decisions`. A linked decision requires a
  real message-to-card link. Acknowledging the batch defers its remaining offered rows
  until the next fresh scheduled pass, and later arrivals can raise a new work item now.
  A message stays pending until a decision regardless of the remote read flag.
  Ordinary mail lookup includes recent known dispositions and distinguishes legacy
  batch handling from an individual decision.
- **A-22** The harness checks received mail against reply headers, then a sender who corresponds
  with exactly one open card, then recognition hints. A hint matches the sender's email address
  or a full reference token in the subject. Hints suggest a card when they match exactly one
  open card. Sent mail uses reply headers or recipients that all point to one card. The harness
  MUST NOT write `card_links`; the agent links. `find` shows the suggestion on every copy of the
  message, found by message key.
- **A-23** Older mail needs the owner's word. When a scan starts and the uncovered span
  (now minus the watermark) is more than `MAIL_STANDARD` (24 hours), it reads the last 24
  hours as normal and **holds** the older part (`held_from`..`held_to` on `mail_watermarks`,
  state `asking`) with an estimate of its size (a few header pages counted, the rest
  extrapolated by time; never a full read). One event of kind `source.stale`, reason
  `older_mail`, subject the source and discriminator `older:<held_to>`, tells the agent the
  exact span and the estimate; its work item's next call is `doctor` (it never carries the
  answer). The agent asks the owner in chat. A yes is `next` with the question's event
  listed under `older_mail` (which also marks it handled): the state becomes `approved` and
  each later tick reads the held span oldest-first with its own page budget, moving
  `held_from` forward until nothing is left. A question marked handled without being listed
  there is a no: the state becomes `declined` and nothing more is read. The span stays on
  record and is reported again as its own `source.stale` event (reason `older_mail_declined`,
  which names the span and does not ask); `doctor sources` (`sources.older_mail`) warns about
  it; a later yes still works from that event's handle. Every answer is an audit row (`mail.older_yes`, `mail.older_no`). A yes is
  refused for a question that is not an old-mail question or whose span has changed. A second
  long gap while a span is held extends it from its start and asks again. The first look back
  of a never-watched source is not held. Rows are not pruned inside a held span.

### Calendar conflicts

- **A-26** `calendar.conflict` is raised for each pair of the owner's events that overlap in
  the next 14 days (`CONFLICT_WINDOW`), earliest first, at most 10 at once. The tick reads every
  healthy calendar read-only (up to 4 pages of 250). Not counted: cancelled events, all-day
  events, events the owner declined, events that only touch, and a copy of one event held by
  two calendars (same uid and start, or same title and times). The summary gives the time and
  the calendars, never the titles (E-8); the key is the pair, so a moved event is a new
  conflict. Its next call is a `find` of the calendars for the overlap; the rule
  `calendar.conflict` rides with it. A calendar that is not healthy, or not read to the end,
  leaves existing conflict events as they are (silence proves nothing). The agent may mark it
  handled; it does not come back while the pair still overlaps. A pair the agent recorded with
  `keep` kind `pair` (T-10e) is not flagged. Two events with the same start and end and a shared
  title word are raised as a "Possible duplicate" in the same event kind, for the agent to
  record as `same`, or as `no_clash` if they are not one event.

### Upkeep work (card rotation and calendar labels)

- **A-32** `card.rotation_due` is raised once per card in the pass's rotation (06, M-45) and
  `calendar.label_needed` once per upcoming event without a category, both only when a scheduled
  pass starts (`tick.refresh_upkeep_work`, called by `start`), never on an ordinary tick or for an
  interactive session; ticks never evaluate or expire them. A resumed pass is offered again the
  cards it was given and has not decided, not a further set. An event closes when its card is
  written or checked, or when its calendar event gets a label; an undecided one is offered again
  at the next pass. Priorities 38 and 35, below mail. The rotation line names the card and counts
  only; a card with old-system notes is raised as `card.review_due` (`context`) instead.
- **A-33** `calendar.label_needed`: the pass reads each commitments calendar for the next
  `LABEL_WINDOW_DAYS` = 7 days (up to 3 pages of 100; no provider writes; information-only
  calendars, declined, cancelled and test-marked events are left out) and offers the earliest 40
  events whose identity (`memory/labels.event_identity`: title, times, all-day) has no
  `event_labels` row. The same event on two calendars is one item. The subject is the event handle
  and the line gives its time, never its title (E-8). The next call opens the event; the agent
  labels it with `keep` kind `label` (category from the seven words, optional short title; rule
  `calendar.label`). A calendar not read in full leaves existing label events as they are.

### Folder sync (before any read of a mail source)

Thunderbird reads from its own local index. It syncs Inbox, Sent, Drafts and Trash when the bridge
asks, but All Mail, label folders and filing folders lag until Thunderbird syncs them. So the
harness syncs every folder the scan reads and waits (owner ruling 2026-11-24 night). Code:
`attention/sync.py`; the connector side is `FolderSync` in 08-ports.md (P-20 to P-22).

- **A-24** Before a scan reads a source, and when an agent starts, the harness syncs each folder
  the scan reads (A-20: every folder except Trash, Junk and Drafts) whose last sync is older than
  `mail_sync.fresh_minutes` (default 10), plus any that failed last time, and waits for the answer.
  A connector that does not implement `FolderSync` reads the server directly and is not asked.
  Each folder's last sync is recorded (`mail_sync_folders`), and per source the time all folders
  were last in sync (`mail_sync.complete_at`: the oldest folder's sync time, set only when every
  folder has synced and none is failing).
- **A-25** A folder that will not sync never blocks the scan for long and is never silent. One
  sync of one source stops at `mail_sync.time_limit_seconds` (default 300), and all the syncing in
  one tool call (every source, the tick's and `start`'s together) shares that one limit: sources
  are synced in turn, and a source the limit cuts off is not asked, is reported like a folder that
  would not sync (code `time-limit`) and is tried on the next tick. The scan then reads on
  with what it has, and one `source.stale` event (reason `sync`, discriminator `sync`) names how
  many folders did not sync and their roles. Folder names are remote text (E-8), so the names go
  to `doctor sources` (`sources.sync`, counts) and to the pass report, which says "Partially
  verified" and lists them. The failed folders are asked again on the next scan, tick or agent
  start; the event ends when they sync, and the report facts name only folders still failing
  when it is written. A folder that has not failed before is asked again inside
  the same run until the limit; a folder that failed on an earlier run is asked once per run, so
  one stuck folder costs one short wait per tick, not the whole limit. Roots, containers and saved
  searches hold no mail and count as in sync.
- **A-26** A few minutes before a scheduled pass (`schedules[].presync_minutes`, default 5, 0 turns
  it off) the tick syncs every folder last synced longer ago than that, so the agent's pass finds
  them fresh. Several ticks in the window sync once. The lead should be at least the time between
  two ticks. A pass noticed after its time is covered by A-24 when the agent starts.
- **A-27** While a folder would not sync, mail may have reached it dated before the watermark moved
  on. When it syncs again the scan reads that one folder on its own, from its last good sync (an
  hour earlier, at most a day back) to now, over as many ticks as it takes. Mail that sat in a
  stuck folder for more than a day is not read by this: the span before the one-day limit is
  held and the same older-mail question (A-23, `source.stale` reason `older_mail`) is raised for
  it, so nothing is skipped silently. The question covers the whole source over that span; mail
  already read is not read twice.

## Delivery

1. **Pull.** `start` and `next` return the highest-priority non-terminal
   events as `WorkItem`s: handle, kind, one line, one exact tool call.
2. **Piggyback.** Every reply may carry up to 3 `notices` for events of
   priority 80 or more that this session has not been shown.
3. **Wake.** `chamberlain tick` exits with status 10 when undelivered events
   exist and no scheduled pass is in progress (a chat never counts); a per-agent wake adapter may act on that.
   The harness works without one.

- **A-9** `start` returns at most 5 work items; `next` at most 10. Neither
  returns bodies. A work item's `next` MUST be a valid call (E-4).
  The first offered mail-triage work includes the open cards and filing folders (T-7a).
  The pull records delivery only after it fits the work and any first index page in the reply.
- **A-10** A session is a row: `handle`, `agent`, `purpose`, `started_at`,
  `last_seen_at`, `ended_at`. It ends after 4 idle hours or when a new
  `start` supersedes it for the same agent label. Ending a session deletes
  its guidance deliveries, cursors and session-owned artifacts (M-3). The
  schedule and session record held here replaces any reliance on chat
  titles. Sessions are keyed by agent label AND purpose: a scheduled run and a
  live chat never supersede each other (R10). A scheduled session whose local
  start day is not today (`StartRequest.scheduled_day`, given by the wake
  adapter) with no live user turn is stopped on every tool with
  `session.stale`, the port of the old wrong-day guard (`Hooks.guard`).
- **A-10a** With `tick.dispatch_passes` enabled, new scheduled sessions must provide the
  token from a dispatch reservation for the current date in the schedule's zone. This zone
  also governs the stale-day guard for the bound session. Chats and daily reports use the
  profile's zone. The session and exact run attach in the same transaction that consumes
  the token. Reserve before delivery and retain uncertainty after
  an ambiguous outcome. Only the operating-system tick can resume an existing verified day chat
  through the private server after checking that Desktop is unavailable, before any native
  delivery attempt. A retry requires an ended pass in its original due window
  without a kept report, a later started pass, or recorded operations since the attempt began.
- **A-10b** Planning records elapsed occurrences on earlier schedule-local days as `missed`
  within the run retention window. History starts after a successful planner observation of
  the current schedule while enabled and eligible for automatic planning. The observation and
  run rows commit together. A changed schedule rule, pause or resume starts a fresh history
  boundary. Historical misses never raise `schedule.pass_due` or receive a session.

### Staged passes

A scheduled pass dispatched by the harness is split into stages so a mid-size model keeps each
turn in mind. `runs/stages.py` is the one place that says which event kind belongs to which
stage; kinds are matched by their string value and an unplaced kind falls back to `report`.

| Stage | Event kinds |
| --- | --- |
| `cards` | `card.review_due`, `card.rotation_due`, `action.due`, `reminder.due`, `owner.action_answered`, `user.note`, `grant.needed` |
| `mail` | `mail.new_unmatched`, `send.missing`, `operation.uncertain` |
| `calendar` | `calendar.conflict`, `calendar.label_needed` |
| `maintenance` | `storage.over_budget`, `storage.orphans`, `update.available`, `harness.review`, `grant.tidy_due`, `grant.review_due` |
| `report` | `report.due`, `schedule.pass_due`, `source.stale`, `source.sign_in_needed`, anything else |

- **A-34** *Plan.* When a pass is dispatched the harness counts what is open from the store alone
  (`runs/staging.py`): live events, handled events that a new pass offers again
  (`RERAISE_AT_PASS`), and messages waiting for a decision (deferred ones included), counted as
  messages, not as `mail.new_unmatched` events. The pass's own `schedule.pass_due` and
  `report.due` are not counted, nor are upkeep events (`stages.UPKEEP`: `card.rotation_due`,
  `calendar.label_needed`), which only exist once a pass has started (A-32). A total of
  `SMALL_PASS` (6, `runs/tuning.py`) or fewer is one
  turn that works the stages with items, then `report`, in order. A larger pass is one queued
  turn per stage with items, and `report` last; more than `MAIL_BATCH` (15) waiting messages
  split the mail stage into further turns. The plan is stored with the dispatch
  (`pass_dispatches.plan`). A session without a plan (a rehearsal) works every stage in one turn.
  *Upkeep in the plan.* A pass that runs anyway also counts the rotation it will be given from the
  store alone (`memory/rotation.pass_size`, the same sizing `start` uses) into the cards stage,
  and always includes the calendar stage, because label events are found only at `start` and
  reading calendars in the pre-check is too costly. Neither counts towards `SMALL_PASS`: only real
  work makes a pass several turns. Upkeep never counts in "nothing new" (A-35), so it alone never
  wakes an agent.
- **A-35** *Nothing new.* An automatic pass with nothing open is recorded as `finished`, with no
  session and no `started_at`, linked to today's daily report, and no turn is queued; the live
  report is left as it is. It is never chosen for the first pass of a schedule-local day (no
  daily report owner yet, or a profile that keeps one report per pass), when any source is not
  `ok`, was not checked within 90 minutes, has no `fresh_as_of` within 3 hours, when a folder
  failed to sync or mail is held back as too old, when the profile has no source, or when the
  owner has an unread note, an answer, or an answer since the last pass started. Run now and
  Run again are never skipped.
- **A-36** *Stages in `next`.* `next {stage}` offers only that stage's items. On a stage's first
  call it first offers live items of earlier stages that this session was never shown. When
  nothing more is offered, an offered item still without a disposition (not `handled`) is
  listed once more with `stage_complete` false. After that, undecided items stay unseen until
  the `report` stage offers them (a roll-over), and the stage is complete. `schedule.pass_due`,
  `report.due` and events that only close with their cause are never asked about. A part of a
  split mail stage is complete when no more than the following parts' share of messages waits.
  Once a session has begun a stage, replies to other tools carry no piggyback notices (A-9
  pull covers every item in its own stage). Progress is kept on the guidance ledger (`stage.begun`, `stage.asked`, `stage.done`,
  `stage.offer`, `stage.rolled`); the harness never queues a stage again.
- **A-37** *First turn and later turns.* The first prompt keeps the pass's opening sentences
  (chat title, dispatch code) and calls `start`, which offers only the first stage's items.
  Later prompts never call `start`. They name the session `start` returned, and the dispatch
  code as the fallback: `next` with `scheduled_dispatch` and no `session` resolves the session
  the code started (`Hooks.resolve_session`).
- **A-38** *Owner groups.* The owner's own rules (`owner_rules.py`, `where`) arrive when their
  stage first asks for work: `mail` with the triage index, `calendar` and `report` through the
  decorator, once per session (`runs/stages.py`, `OWNER_GROUP`). `start` carries the `start`
  group. No rule text is copied.
- **A-39** *Settling.* A pass of several queued turns is settled by the desktop's end-of-turn
  proof only after its session has been quiet for `STAGE_GRACE` (30 minutes); otherwise by the
  idle end (A-10). A queued turn that never runs raises nothing: the report stage or the next
  pass picks up what is left.

### Out-of-date code, and the digest

- **A-40** *Code guard.* A long-running process (Codex's MCP tool server, the viewer) records a
  code fingerprint when it starts (`codeprint.py`, the one place the logic lives): the Git HEAD
  of the checkout, read from the `.git` files (a plain checkout, a linked work tree, a detached
  HEAD or `packed-refs`), or, when the code is not a Git checkout, the package version with the
  highest bundled migration number. Every tick compares it with the code on disk. When they
  differ the tick runs its read-only work and its `always` steps (crash recovery, planning runs)
  but skips `TickSteps.extra`: the storage sweep, write maintenance, update check and review. It
  logs once. A fingerprint that cannot be read just now (mid-update) is no change.
- **A-41** *Telling the agent and the owner.* While the fingerprint differs, `start` replies carry
  `restart_needed`, one plain line saying Chamberlain was updated since the tool server started
  and that the app of the configured agent (`tick.agent`, named from `agents.py`: Codex or Claude)
  needs restarting; the agent tells the owner. The viewer's `/api/report` carries its own line, as
  the stale process there is the viewer; the agent's line is written in `codeprint.py`, the viewer's by `SelfRestart.note` (a viewer that cannot restart itself says to close it and start it again). The viewer
  restarts itself (`surface/viewer/restart.py`), with no click and no new window:
  - *Detection.* From the idle hook on the serving thread, at most every 30 seconds, never in a
    rehearsal. A viewer made with an injected opener or app (a test's) does so only when given a
    `SelfRestart`.
  - *Idle.* It waits until `ViewerApp.busy()` is false, the one answer: any background job
    running (each is counted from the moment it is started until it ends, in one `Activity`: a
    chat delivery, so a Claude turn, a Codex queue and its fallback turn; a manual pass start; a
    transcription; a model download), or a refusal not yet audited.
    The report's line then says the viewer will restart itself once its work has finished.
  - *Preflight.* A child process with the same interpreter imports the new code (the command line
    and the viewer server) within 60 seconds. If it fails, the viewer keeps serving, logs, and
    its line says the update could not be loaded and the old viewer is still running; the new
    code is tried again no sooner than 5 minutes later.
  - *Hand-over.* The viewer stops serving, closes the store and the listening socket, and starts
    a detached replacement (`viewer --port <same> --no-open --resume-token`, hidden from help).
    The token file and presence stay. The replacement reuses `run/viewer.token` only if it is the
    file `create_token` writes (a plain file of that shape, private to the user where there are
    file modes), retries the port for 10 seconds, and keeps the page's heartbeat, so the open
    window works unchanged and nothing opens. If it cannot have the port or the token it starts
    as a normal viewer on a free port and opens the window. For 15 seconds after a hand-over
    another start finds the replacement instead of starting a second viewer.
  - *Page.* Every response carries `X-Chamberlain-Code`, a short name of the code the viewer
    started with (`codeprint.started_id`). When it changes the page reloads, but not while the
    owner has something unsent (a chat draft, a draft being edited, a recording or its
    transcription, a focused field with typed text); a muted line says the page will refresh when
    the message is sent or cleared. A failed request while a restart is expected (the report or the
    heartbeat said one is) or for 30 seconds after the code changed shows "Reconnecting…", not
    an error; any other failed request is reported as a failure. The viewer hands over no sooner
    than 20 seconds after it first knew it was out of date, so every page's heartbeat has said so.
    The preflight runs on its own thread; the serving thread never waits on it.
- **A-42** *Digest.* On the first `next {stage: "report"}` of a session (a queued report turn, or
  an inline pass reaching the report stage) the reply carries `digest`, built from the store for
  that session (`runs/digest.py`), once: mail decided by disposition and the cards most linked;
  sends made, drafts saved or held (the report facts' change lines); cards created, updated and
  closed, and cards checked and kept with the reasons given; calendar categories set (counts, no
  titles); items offered and left undecided, with handles and whether rolled over; and the actions
  waiting for the owner. At most `DIGEST_MAX_CHARS` (1800), every line bounded, general wording.
  A card changed only by linking mail shows as updated; the store records no merge, so a merge
  shows as a close with its outcome.

### The agent that runs passes

- **A-43** *Choice.* `tick.agent` is `codex` (default) or `claude`; `chamberlain agent [name]`
  shows or sets it, editing the profile in place (comments kept). `claude` always
  dispatches from the tick (`TickConfig.dispatches`): Claude has no automations to hand the
  passes to. The setting is read when an app opens, so a running viewer keeps the old one until
  restarted. With `codex` nothing in A-34 to A-42 changes.
- **A-44** *Claude turns.* A Claude pass takes the private route's shape: one headless
  `claude -p` turn per stage, in order, in the day's session. The session ID is minted with the
  claim (`system_state` key `chat.claude_days`, a day to a UUID) and kept for the day. The first
  turn creates it (`--session-id`, `--name "Mail check DD/MM/YYYY"`, the harness titles the chat
  itself, so the prompt omits the `set_thread_title` sentence); every later turn, in the same
  working folder, resumes it (`--resume`). A session exists once its transcript does, which
  decides `--session-id` against `--resume`. Turn 1 must have started the pass (the claim is
  `started`, read on a connection of its own); otherwise the pass is `operation.uncertain` and no
  later stage runs. A later stage that fails is logged and the next still runs.
- **A-45** *The agent's folder and permissions.* The agent works in `<data root>/agents/claude/`
  (M-25), where the harness keeps, unchanged when already right, a `CLAUDE.md` with the agent's
  rules (not the repository's developer instructions) and `mcp.json` with the Chamberlain tool
  server, added to the owner's own Claude Code setup (their tools, settings, servers and
  plugins are kept). Every turn, including a resume, passes `--permission-mode auto`
  (`CLAUDE_PERMISSION_MODE`, never `bypassPermissions`), `--mcp-config` and an `--allowedTools`
  list of exactly Chamberlain's tools, so they never wait on a prompt. Model and effort are
  `CLAUDE_MODEL` and `CLAUDE_EFFORT`.
- **A-46** *Failures.* Signed out (`claude auth status`, or the turn's own error), a usage limit
  and a missing executable are definite starts that did not happen: they release the claim
  (`source.sign_in_needed`, `source.unavailable`, `source.not_configured`) and the message tells
  the owner what to do. A timeout, unreadable output or any other failure may have run:
  `operation.uncertain`. Replies from the model are matched, never repeated in a message. The
  tick's task allows one instance (`IgnoreNew`) and 30 minutes, so a pass is bounded by that
  limit as well as by `TURN_TIMEOUT` per turn.
- **A-47** *Settling.* The desktop's end-of-turn proof (A-39) for Claude is the session's
  transcript: the pass's `start` call with its dispatch code, and an assistant message that ended
  its turn as the last record. A later stage's prompt after it makes it false again.
- **A-48** *The viewer's chat.* With Claude the chat reads the day's transcript
  (`<config>/projects/*/<session>.jsonl`, found by session ID): the owner's words, Claude's text and
  the names of the tools it used, never tool results (also written as `user` records) or thinking.
  A message from the chat box is one `--resume` turn with A-45's arguments, run in a background
  worker, and is refused while a pass is queued or running or another message is being worked on:
  two turns must not share a session. The page's Codex links are hidden. `GET /api/chat?after=N`
  returns one page (at most 200 items and 1 MiB) with the next `after` offset and `more`: true
  when the page stopped at that limit with a complete record already waiting (never for a record
  still being written), so the page asks again at once; otherwise it polls at its usual pace.
  The agent's replies are shown as formatted text built from DOM nodes, never markup.
- **A-49** *Switching.* Changing `tick.agent` expires a pass still queued or uncertain in the old
  agent's chat (`release_for_switch`): the new agent cannot run it, it would block every later
  claim, and a late `start` with its code in the old chat is refused. The next tick claims the
  pass afresh for the new agent.

## Guidance rules

One YAML file per rule in `src/chamberlain/guidance/`, named `<id>.yaml`:

```yaml
id: send.uncertain
version: 3
title: A send may have gone out
when: {event: operation.uncertain, intent_kind: mail.send}
text: >
  This send may have gone out. Do not send again. Call reconcile with the
  operation handle; if it stays uncertain, tell the user what is known.
max_chars: 400
once_per: operation
priority: 90
```

| Field | Rule |
| --- | --- |
| `id` | `[a-z0-9_.]{3,40}`, unique, equals the file name. |
| `version` | Integer, raised on any change to `text` or `when`. |
| `title` | At most 60 characters; shown in the `guide` index. |
| `when` | Exactly one trigger key (below) plus optional equality filters. |
| `text` | Judgment only: when, whether, what to tell the user. |
| `max_chars` | At most 600. `len(text) <= max_chars`. |
| `once_per` | `session`, `card`, `operation`, `event` or `always`. |
| `priority` | 0 to 100. |

Triggers: `event: <EventKind>` (the reply delivers or concerns such an
event); `tool: <name>` (that tool is being called); `result: <path> <op>
<value>` (a condition on the reply, for example
`coverage.complete == false`); `error: <code or category>`. Result filters
use dotted reply paths and match by equality.

- **A-11** Guidance MUST NOT contain command syntax, field names, JSON,
  code or example calls. Syntax comes from the schema and from errors
  (E-13). A test rejects rule text containing `{`, backticks around tool
  arguments, `--` flags or any request field name followed by a colon.
- **A-12** Sizes are enforced in the gate: each rule within its `max_chars`
  and within `RULE_MAX_CHARS` (600); all rules together within
  `GUIDANCE_TOTAL_CHARS` (12,000).
- **A-13** At least 90 percent of rules MUST have a trigger other than
  being fetched with `guide`; a rule with no possible trigger fails the
  gate.
- **A-14** Rules mention only the nouns of `01-domain.md` (D-1).

### Selection, per reply

1. Collect rules whose trigger matches this tool call, reply or event.
2. Drop any already delivered in this session at this version for the same
   `once_per` scope key (`guidance_deliveries`).
3. Rank by priority, then ID.
4. Fit whole rules into `GUIDANCE_REPLY_CHARS` (800). Never cut a rule.
5. For each rule that does not fit, emit a pointer `{id, version, more:
   "guide <id>"}` (pointers cost 60 characters of budget each; at most 3).
6. Record the full texts and pointers that actually reached the reply. An explicit call to
   `guide` can still retrieve the full text.

- **A-15** Selection is deterministic: same state, call and reply give the
  same rule IDs in the same order.
- **A-16** A rule with priority 90 or more that does not fit displaces
  lower-priority rules rather than becoming a pointer.
- **A-17** `guide <id>` returns the full text regardless of the ledger and
  records a delivery.

### Overrides

A private override is a patch file in `<data root>/config/guidance/`:
`{id, base_version, op: append | replace | disable, text?}`.

- **A-18** An override applies to one rule. There is no wholesale copy.
  When `base_version` is behind the shared rule's version, the override
  still applies and `doctor --check guidance` reports it for re-checking.
  The patched text obeys the same size and content rules.

## The decorator

- **A-19** The app calls `attention.decorate(ctx, tool, request, reply)`
  once per reply, after the handler. It may set only `next` (when the
  handler left it empty), `guidance` and `notices`. It MUST NOT change
  `ok`, `data`, `coverage` or `error`, and it MUST keep the reply within
  `MAX_REPLY_CHARS` by dropping guidance to pointers before anything else.

## Tests that define done

Scenario tests: given this store state and this tool call, exactly these
rule IDs and these notices are delivered. Budget tests for A-12 and A-13.
Inbox property tests for A-1 to A-3 (random detect, deliver, handle,
condition-clears sequences never produce two live events for one key and
never lose a true condition).

### Owner instructions (track f-import)

- **A-28** The owner's own rules live in the private file `<data root>/config/owner-instructions.yaml`
  (a mapping `topics`, each with `text` and an optional `where`: `start`, `mail`, `report`,
  `calendar` or `send`; a topic with no `where` is placed by its name, else `start`; a name containing
  `send` goes to `send`). They are the owner's
  words, not untrusted text, so the A-11 and A-14 content checks do not apply to them. Topics with
  the same `where` form ONE rule (`owner.<where>`), priority 66, delivered once per session at that
  trigger (`start`; a mail batch to triage; `report.due`; a calendar `find`; a `propose` whose `intent.kind` is `mail.send`,
  `mail.draft_save` or `mail.draft_update`, and no other write: the `send` group). A guidance filter
  names a top-level request field or, with a dot, a field of a nested one (`intent.kind`); an
  unknown nested name is a trigger problem like any other (A-13). The mail group
  arrives with the triage index (A-30). Each other group arrives whole, once per session,
  outside the guidance budget, in numbered parts of at most `RULE_MAX_CHARS` when it is longer
  (`owner.start`, `owner.report`, `owner.calendar` and `owner.send`; the triage index leaves room for them).
  A group over 3,000 characters arrives as a pointer (`guide owner.<where>` returns the whole
  text). A file that cannot be read is skipped and shows in `doctor --check guidance`.

### Mail triage guidance

- **A-30** The first mail triage context of a session includes `mail.unmatched` and the owner's
  mail and filing rules, when present. They are carried in `triage_rules` before the open-card
  and folder lines and page through the same cursor. Their text does not count against the
  ordinary guidance budget. Every reply still fits the envelope cap. A long private rule is
  split into numbered parts without changing its wording.

- **A-31** Pending mail that has left the mailbox is cleared. At each tick, about once a day per
  pending message, the harness looks it up by Message-ID and stamps it seen (`refs.last_seen_at`)
  if it is in a scanned folder. A message not seen for 3 days and missing again now is decided as
  `dismissed` (deciding session "harness: no longer in the mailbox"). A source with folders that
  did not sync, or a search with gaps, changes nothing.

## Rehearsal reads

- **A-29** A rehearsal uses Thunderbird's current mail cache without requesting folder
  refreshes. Mail scans cover the cached rows in the copy and source health remains unverified.
  Rehearsal reads Owl calendar events without running its active freshness probe. A simulated
  delivery check with an approved grant records its send without waiting for or claiming real
  delivery. Rehearsal does not automatically open the viewer or manage Thunderbird's process.
  A rehearsal emits its report prompt as soon as the scheduled session is attached, even
  before the next source collection is due.
