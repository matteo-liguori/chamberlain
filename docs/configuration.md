# Configuration: `config/connections.yaml`

One private file in the data root tells the harness which mailboxes and calendars exist,
how writes are governed and when scheduled passes run. It is validated on every start
(`chamberlain config validate`); `chamberlain config show` prints it without secrets.
Unknown keys are rejected, so a pasted password fails validation: secrets live only in
the operating system's credential store, and this file names them.

```yaml
version: 1
timezone: Europe/London          # the day used by schedules and the wrong-day stop
bridge_dir: bridge               # Thunderbird native-host files (never swept)

sources:                         # id prefix gives the role: mail:, calendar:, contacts:
  mail:work:
    kind: thunderbird
    account_id: account1
    inbox_folder_id: account1://INBOX
    # sent, drafts and trash folder ids as written by `chamberlain import` or setup
    sent_copy: client            # default client: Thunderbird files the Sent copy. server: the
                                 # server keeps its own copy, so Thunderbird files none (see below)
  calendar:primary:
    kind: google                 # or caldav, owl
    account: you@example.com
    calendar_id: primary
  calendar:icloud:
    kind: caldav
    url: https://caldav.icloud.com/.../calendars/home/
    username: you@icloud.com
    credential: icloud           # name in the credential store
    address: you@icloud.com      # optional; the address invitations are sent from and answered as.
                                 # Needed only when the username is not an email address.
                                 # Without any address the calendar sends no invitations.
    commitments: true            # default true. false: a calendar kept for information (a
                                 # family or shared calendar); read and reported, never a clash.
    test_only: false             # default false, any source. true: only `chamberlain live-test`
                                 # uses it; daily operation (collect, sync, the pass report, the
                                 # viewer, `find` without a source) skips it. `find` with that
                                 # source named still works. Use it on the live test's mailbox and
                                 # calendar. Calendar events carrying the live-test marker are
                                 # also left out of the viewer calendar and the clash check.

grants: {review: monthly}        # off keeps standing permissions until withdrawn
write_policy: {}                 # optional overrides of the grant rules (G-12a defaults)
budgets: {}                      # optional storage budgets (M-27 defaults)

schedules:                       # scheduled passes; applied at every start
  - name: morning
    kind: mail                   # mail or calendar
    at: "09:00"
    zone: Europe/London          # optional, defaults to `timezone`
    weekdays: [1, 2, 3, 4, 5]    # 1 = Monday ... 7 = Sunday; default every day
    enabled: true
    presync_minutes: 5           # sync mail folders this long before the pass (default 5, 0 = off);
                                 # `schedule install` adds one tick at exactly this time

tick:                            # the operating system tick (`chamberlain schedule install`)
  every_minutes: 60              # housekeeping between passes (default 60); re-run install after a change
  agent: codex                   # which agent runs the passes: codex (default) or claude (`chamberlain agent`)

viewer:
  open_on_start: false           # open the viewer whenever an agent session starts (its own app window, reused)
  notify_owner_on_pass: false    # Windows toast when a finished scheduled pass leaves new things for you
  voice: local                   # dictation engine: local (on this computer) or browser; unset until you choose
  theme: system                  # system (default), light or dark
  # voice and theme are the viewer's remembered choices: picking one in the viewer writes it here
  # (your comments stay), so a new viewer launch on another port still has it.

mail_sync:                       # how fresh Thunderbird's folders must be when mail is read
  fresh_minutes: 10              # a folder last synced longer ago is synced again (default 10)
  time_limit_seconds: 300        # all syncing in one call gives up after this long and goes on (default 300)
  delivery_check: true           # a stale mailbox gets a fallback delivery check (default true)
  delivery_check_seconds: 300    # how long that check waits for its message (default 300)

authorised_senders:              # who may instruct by email (see docs/permissions.md)
  owner: [you@example.com]       # a verified email from these counts like chat
  others:
    - address: assistant@example.com
      scope: [calendar.create]   # intent kinds, or ask_only
      note: my PA
  # trusted_authserv_ids: [mx.google.com, "*.outlook.com"]   # whose Authentication-Results to believe

read_state:                      # when the harness may mark mail read (default: never)
  filing_marks_read: false       # a filing move marks the message read
  reporting_marks_read: false    # after a pass report is kept, the mail that pass handled is marked read

updates:                         # daily check for a newer release tag (reads tag names only)
  enabled: false
  remote: origin

review:                          # the harness watches how the agent works outside it (docs/review.md)
  enabled: true                  # default true; false stops the transcript scan and the reviews
  new_patterns: 5                # a review is raised once this many new workarounds were logged,
  min_days: 3                    #   but not within this many days of the last review,
  max_days: 60                   #   and after this many days if anything new was logged at all
```

`chamberlain import <old data root>` writes this file from an old installation's profile
the first time and never overwrites it afterwards. The old `schedule.morning` and each
`schedule.continuations` time (`HH:MM` or minutes after midnight) become daily `mail` passes, and
`updates.enabled` and `updates.remote` carry over; other old settings are listed as unmapped in
the import report. Before the scan reads a mail source, and when an agent starts, the harness asks
Thunderbird to sync every folder the scan reads and waits (`mail_sync`). A folder that will not
sync within the time limit is named in the pass report ("Partially verified"), raised as a
`source.stale` event, and tried again at the next tick. The scheduler side is described in
[scheduling](scheduling.md); cutover in [cutover](cutover.md).

The normal freshness check can fail for a moment when Thunderbird is busy. When it says a
mailbox is `stale` (never when it says unreachable), the harness may run a fallback delivery
check: it sends one marked message ("CHAMBERLAIN DELIVERY CHECK ...") from the mailbox to its own
address, waits up to `delivery_check_seconds` for it to arrive in the Inbox, then moves it to
Trash. If it arrives, the mailbox counts as fresh and the report says it was confirmed by a
delivery check; if not, it stays `stale` and the report says the check also failed. It runs at
most once per mailbox in 3 hours, never for `test_only` sources, and only with a standing
permission for the mailbox that your click in the viewer confirms (see
[permissions](permissions.md)). Without that permission the harness proposes it once and sends
nothing. Set `delivery_check: false` to turn the fallback off.

### `sent_copy`: one copy in Sent

Thunderbird puts a copy of every message it sends in the bound Sent folder. Exchange and Office
365 usually save their own copy as well when they accept a message, so each send then shows two
copies with the same Message-ID (Gmail merges them into one). Set `sent_copy: server` on such a
mailbox: Thunderbird then files no copy, and the harness checks the send by finding the server's
copy in Sent after a folder sync. `chamberlain doctor` warns (`sources.sent_copies`) when a
mailbox's recent Sent mail holds two copies of one message.

### `read_state`: marking mail read

Mail stays unread by default. Turning an option on does not allow anything by itself (the agent
could edit this file). Marking mail read also needs a standing permission for the mailbox with
"mark read allowed", which only your click in the viewer confirms. When an option is on and the
mailbox has no such permission, the harness proposes it once (never confirms it) and mail stays
unread until you click. After you confirm it: with `filing_marks_read`, a filing move marks the
message read; with `reporting_marks_read`, once a pass's report is kept, the mail that pass was
shown, handled and reported is marked read. Mail that arrived after the pass showed its batch, and
mail no pass handled, is never touched. Each message is tried once; results are per message in the
usual write record. `chamberlain import` sets both options from the old settings
`filing_changes_read_state` and `reporting_marks_read`.

## `owner-instructions.yaml`: your own rules for the agent

A private file next to `connections.yaml` (never in Git):

```yaml
version: 1
topics:
  filing:                # any name you like
    where: mail          # start (default), mail (when new mail is shown), report, calendar or send
    text: |
      File receipts under Finance. Never file mail from my solicitor.
```

Topics with the same `where` reach the agent as one block, once per session, at the moment it is
useful (the start of a session, a batch of mail to triage, writing the report, looking at the
calendar, proposing an email to send or save as a draft). It is your own wording, passed on as it is. A block longer than 600 characters is not
put in the reply: the agent gets a short pointer and reads the whole text when it needs it.
`chamberlain import` fills this file from your old private instructions, standing facts and
keyword watches (see [cutover](cutover.md)). Changes apply at the next tool call.

## `live_test`: what `chamberlain live-test` may touch

Off by default. When `enabled` is true the command may create clearly marked mail and events
on the sources listed here, and only these. Details and cleanup rules: `docs/live-test.md`.

```yaml
live_test:
  enabled: true
  mail:                              # mailboxes a test may use (each must be a configured source)
    mail:work:
      address: you@example.com       # this mailbox's own address; tests send ONLY to owned addresses
      scratch_folder: Archive        # optional folder id or name for the file-and-back test
    mail:home:
      address: you@example.org
  pairs:                             # cross-account sends between owned mailboxes
    - {source: mail:work, to: mail:home}
    - {source: mail:home, to: mail:work}
  calendars:                         # writable calendars a test may use
    calendar:primary:
      invitee_mail: mail:home        # optional: the owned mailbox the invitation scenarios invite
      invitee_calendar: calendar:home  # optional: that account's calendar (answers the invitation)
    calendar:home: {}
  approve_calendar_edits: false      # true: the runner records per-operation evidence citing this
                                     # setting, so calendar update and delete tests run unattended
  arrival_wait_seconds: 120          # how long to wait for a sent message to arrive
```

Unknown keys are rejected. A `mail` entry for a Thunderbird source must carry that source's
own mailbox address. `pairs`, `invitee_mail` and `invitee_calendar` may only name sources
listed here.

Run `chamberlain config add-test-calendar calendar:work` to add an existing calendar
source to `live_test.calendars`. The command validates the updated profile and prints the path
to a byte-for-byte backup when it makes a change. Enrollment leaves the live-test and calendar
edit approval settings as configured.

## Upgrading a private report layout

`chamberlain --data ROOT config report-guide` previews the move from a private slot
layout to the version-2 daily guide. Add `--apply` to save an exact backup under
`ROOT/backups` and install the guide. An existing version-2 guide is kept as written.
Without a private layout, Chamberlain uses the shipped guide.
