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

write_policy: {}                 # optional: sends_per_hour, which may only be lowered (default 200)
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
  agent: codex                   # which agent runs the passes: codex (default) or claude (`chamberlain agent`, or the chat's switch in the viewer)

viewer:
  open_on_start: false           # open the viewer whenever an agent session starts (its own app window, reused)
  voice: local                   # dictation engine: local (on this computer) or browser; unset until you choose
  theme: system                  # system (default), light or dark
  reading_speed: normal          # read aloud on the report: slow, normal or fast
  read_aloud: cori               # read-aloud voice: cori (built in, default) or server
  # read_aloud_server: http://127.0.0.1:8880   # an external voice (below); only you edit this
  # read_aloud_model: tts-1      # the model and voice names that server expects (these are the
  # read_aloud_voice: alloy      # names sent when unset)
  # voice, theme, reading_speed and read_aloud are the viewer's remembered choices: picking one
  # writes it here (your comments stay), so a new viewer launch on another port still has it.
  # tailnet_name: pc.example-tailnet.ts.net   # the viewer on your phone and laptop (below); off unless set
  # tailnet_port: 18615          # the fixed port it then listens on; change only if the PC refuses it

mail_sync:                       # how fresh Thunderbird's folders must be when mail is read
  fresh_minutes: 10              # a folder last synced longer ago is synced again (default 10)
  time_limit_seconds: 300        # all syncing in one call gives up after this long and goes on (default 300)
  delivery_check: true           # a stale mailbox gets a fallback delivery check (default true)
  delivery_check_seconds: 300    # how long that check waits for its message (default 300)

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

Mail stays unread by default. Marking mail read reaches no one, so it needs no permission: with
`filing_marks_read`, a filing move marks the message read; with `reporting_marks_read`, once a
pass's report is kept, the mail that pass was shown, handled and reported is marked read. Mail that arrived after the pass showed its batch, and
mail no pass handled, is never touched. Each message is tried once; results are per message in the
usual write record. `chamberlain import` sets both options from the old settings
`filing_changes_read_state` and `reporting_marks_read`.

### `read_aloud_server`: an external voice

The viewer reads the report with Cori, a small voice on the CPU. An external voice is the owner's
own tool; Chamberlain only sends text to it on this computer. Installing, starting and looking
after it is up to you. Name its address and the report's Voice choice appears, with Cori and
External.

For each passage the viewer sends `POST <address>/v1/audio/speech`, the common OpenAI speech
request (`model`, `input`, `voice`, `speed`, `response_format: wav`), and plays the WAV that comes
back. A passage is a few paragraphs of the report (about 1,500 characters, paragraphs on separate
lines; the first about 700, so reading starts soon; at most 3,000 are accepted), because a large
voice is quicker per word on longer text. One request is outstanding at a time, so each has its 90
seconds to itself, and the next two passages are kept ready while one plays. Only an `http` address
on 127.0.0.1, ::1 or localhost is accepted. If the server cannot be reached, answers with an error
or sends nothing for 90 seconds, the page says so and Cori reads that passage, when Cori has been
downloaded.

### `tailnet_name`: the viewer on your phone and laptop

Off unless set. Set it and the whole viewer (report, approvals, chat, read aloud, dictation) works
from your other devices over your own Tailscale network. The viewer still listens on 127.0.0.1
only; `tailscale serve` puts an https name in front of it that only your own tailnet's devices can
reach. One-time steps:

1. Turn on HTTPS certificates for your tailnet in the Tailscale admin console (DNS page; MagicDNS
   and HTTPS Certificates). Dictation needs https for the microphone.
2. In `connections.yaml` set `viewer.tailnet_name` to this PC's tailnet name, for example
   `pc.example-tailnet.ts.net` (`tailscale status --json` shows it as `Self.DNSName`, without the
   final dot). Restart the viewer: with this set it listens on the fixed port `viewer.tailnet_port`
   (default 18615) instead of a random one.
3. Run once, in a terminal: `tailscale serve --bg 18615` (the port above). It keeps running across
   restarts. `tailscale serve status` shows the name it serves.
4. In the viewer on the PC choose Devices, then Add a device. On the phone or laptop open the
   viewer's tailnet name, give the device a name and choose Scan the code, then point its camera at
   the QR code on the PC. This works in an iPhone home-screen app too (the camera opens inside the
   page); the camera asks for permission once. The code changes every 10 seconds while the dialog
   is open and each works once, for 20 seconds, so a link copied for pasting must be copied fresh.
   Devices lists the paired devices and revokes one.

**Never use `tailscale funnel`** for this. Funnel puts the viewer on the public internet. Use
`tailscale serve` only; `tailscale funnel status` should say nothing is shared.

A paired device can approve a send. What that means, and how to revoke, is in
[safety](safety.md#the-viewer-gate).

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
  approve_calendar_edits: false      # true: the calendar scenarios run (they create, change and
                                     # delete marked events); otherwise they are skipped
  arrival_wait_seconds: 120          # how long to wait for a sent message to arrive
```

Unknown keys are rejected. A `mail` entry for a Thunderbird source must carry that source's
own mailbox address. `pairs`, `invitee_mail` and `invitee_calendar` may only name sources
listed here.

Run `chamberlain add-test-calendar calendar:work` (needs the developer package) to add an existing calendar
source to `live_test.calendars`. The command validates the updated profile and prints whether it
changed the profile. Enrollment leaves the live-test and calendar
edit approval settings as configured.

## Upgrading a private report layout

`chamberlain --data ROOT config report-guide` previews the move from a private slot
layout to the version-2 daily guide. Add `--apply` to install the guide. An existing version-2 guide is kept as written.
Without a private layout, Chamberlain uses the shipped guide.
