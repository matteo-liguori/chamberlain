# Scheduled runs, the viewer and reports

This page is for the person setting up Chamberlain on their own computer. The contracts are
`docs/contracts/07-attention.md` (events, sessions, R10) and `docs/contracts/05-grants.md`
(the viewer's confirmation channel).

## How a scheduled pass works

1. The operating system scheduler runs `chamberlain tick` once an hour (`tick.every_minutes` in
   the profile, default 60) for housekeeping: reminders, permission timers, recovery, noticing new
   mail. It never decides *what* is due; the schedule record in the data root does (`schedules`
   table, set from your configuration through `chamberlain.runs.schedule.apply_schedules`).
   It also runs once `presync_minutes` (set per schedule, default 5) before each pass. That tick
   asks Thunderbird to sync every mail folder the scan reads and waits for it, so the agent's pass
   finds them fresh. `schedule install` creates both from the profile: re-run it after changing
   pass times. A shorter interval only makes the viewer show new mail sooner between passes. A folder that will not sync
   within the time limit (`mail_sync.time_limit_seconds`, default 5 minutes) is left out, named in
   the report ("Partially verified") and tried again at the next tick. The limit is for all
   mailboxes together within one tool call or tick: they are synced in turn, and a mailbox the
   limit cuts off is reported as not synced and tried at the next tick. When the agent starts, any folder last synced more than
   `mail_sync.fresh_minutes` (default 10) ago is synced again first.
2. When a pass reaches its time on one of its weekdays, the tick records one run for that
   local day and attention raises a `schedule.pass_due` event. Passes never start exactly on the
   minute, and that is not reported: run times are in the `runs` table and each pass reads mail
   from where the last stopped. An overdue pass runs as soon as it can. It is recorded as
   `missed`, quietly and never dispatched, when it first waits more than six hours, when a newer
   pass of the same schedule-local day is also waiting (only the newest runs), or when another
   pass of that day started less than `MIN_PASS_GAP` (2 hours, `runs/tuning.py`) before its time
   or before now. The first pass of a day is never folded into the previous day's. After an offline gap, the next tick records
   earlier schedule-local days as `missed` within the 35-day run history, starting after the
   last observation of the same eligible schedule. A chat with the agent never holds a pass
   back. Only another scheduled pass at work does.
3. `chamberlain tick` prints `{"ran": ..., "wake": ..., "due": [{"run", "schedule", "kind",
   "day"}]}` and exits with status 10 when events wait and no scheduled pass is in progress. The wake
   agent-app automations (or any wake command, below) start the agent. `due` lists one pass at a time (the
   oldest), and none while another pass is being worked, so two passes never share a session.
4. The agent starts with `purpose: scheduled` and `scheduled_day: <day>`. A scheduled start for
   a day that is not today, or a scheduled session from an earlier day, is stopped by every
   tool with `session.stale` (R10). A wake on a later day therefore never works a stale day.
5. The last work item of the pass is `report.due`. It points to the outline with the owner's
   writing guide and facts from the pass. The agent keeps the complete report with `keep`
   (kind `artifact`, `owner` the run handle named in the outline). Each pass finishes when its
   own session keeps an update. A started pass that ends without an update is `incomplete`.
   A pass that never starts is `missed` once it is too late to run or has been folded in (2).
6. The first pass to start on a date owns the daily report for the profile's time zone. Later
   passes and chats replace its text under that owner's handle. The report records who kept the
   latest text and when. Text expires after 30 days by default, with run records retained for
   35 days. The viewer's front page shows the report and any pass that stopped before updating
   it. Individual runs are also listed under **Schedule**.
7. When the first pass of a later date starts, it freezes the previous daily report. Attempts to
   edit a frozen report receive `artifact.owner_ended` with the live owner's handle when one is
   available. Existing version-1 layouts in `config/report-template.yaml` keep their per-pass
   reports, harness sections and next-pass freeze until the owner switches to the daily guide.

### Local scheduled dispatch

Set `tick.dispatch_passes: true` and pause the Chamberlain automations in Codex, and the
operating-system tick runs the whole schedule. Preview `schedule install` before registering its
wakes at the actual pass times as well as the existing pre-sync times. A pass can start up to six
hours after its planned time, on the same date in the schedule's zone. That zone also governs
when a scheduled session becomes stale. The chat and daily report use the profile's zone. Neither
the prompt nor the report facts mention a late start or a skipped pass, and a folded pass raises
no notification. The quiet tick and its normal wake
exit status are unchanged.

When the day has no Chamberlain chat yet, the tick creates it through the Codex CLI with Codex's
default model (set that in Codex settings), queues each due pass into it and opens it. A scheduled
start without a dispatch token is refused, so an automation left running cannot run a second
pass. If the chat cannot be created, nothing is reserved and the viewer shows the problem. The
viewer can find the chat's opening line before a pass runs. Queued prompts inherit the chat's
model. [Desktop commands](https://learn.chatgpt.com/docs/app/commands#chats)

If the operating-system tick confirms Desktop could not start, it can resume the verified
day chat for one bounded turn through Chamberlain's private Codex server. This uses GPT 6.2 Sol,
Medium and has no browser control. An uncertain Desktop delivery still needs to be checked in
Codex before another pass can start. Manual **Run now** and **Run again** require Desktop.

**Pause** stops future automatic deliveries. **Run now** can still start today's pass on a
scheduled weekday if it has no started or completed run. **Run again** is for an ended, current-day
pass within its window, with no report update, no later pass started, and no recorded operation
that may need reconciliation. A pending or uncertain delivery blocks further delivery until it
starts or its window closes. A queued prompt can start only the run named by its one-use token.

### Staged passes

With dispatch on, a pass is not one long prompt. A heavy pass loses things on a mid-size model
("I remember being told, I just didn't get to it"), so the harness splits it into a few short
turns in the same day chat, sized from what it can check in the store, and skips the agent
entirely when there is nothing new. The contract is `docs/contracts/07-attention.md` (A-34 to
A-39); the stage vocabulary, goals and prompt pieces are in `src/chamberlain/runs/stages.py`, the
sizing in `src/chamberlain/runs/staging.py`, the numbers in `src/chamberlain/runs/tuning.py`.

The plan also counts upkeep from the store. When a scheduled pass runs, the rotation it will be
given (a few open cards checked longest ago) puts the `cards` stage in, and the `calendar` stage
is always there so events needing a colour category are worked in it (those are found only when
the pass starts). Upkeep is never "new": it does not stop a pass going quiet, and it does not
count towards the small-pass limit, so it never turns a short pass into several turns.

The stages, in order: `cards` (reviews and rotation, due actions, reminders, owner answers and
notes, permissions needing a decision), `mail` (new mail, sent mail to check, uncertain
operations), `calendar` (conflicts, events needing a colour category), `maintenance` (storage,
update notices, harness review, permission tidy and review) and `report` (the report, source
problems and anything left over). Cards come first so the cards are fresh in mind when the mail
is sorted.

When the tick dispatches a pass it counts what is open, from the store, using the mail sync the
tick already ran:

- **Nothing new.** Nothing is queued and Codex is not asked for anything. The run is recorded as
  `finished` with no session and no start time (the viewer lists it as a normal finished pass),
  and the live report is left as it is. This is never chosen for the first pass of a day (it
  freezes yesterday's report and owns today's), when any source is not fine, unchecked for 90
  minutes or without a freshness time, when a folder failed to sync, when the profile has no
  source, when the owner has answered or noted something, or for the owner's own Run now and Run
  again.
- **Small pass** (6 items or fewer, `SMALL_PASS`). One prompt that names the stages with items,
  then the report, in order. The agent calls `next` with each stage's name and goes on when `next`
  says the stage is complete.
- **Large pass.** One queued prompt per stage with items, `report` last. A mail stage of more than
  15 waiting messages (`MAIL_BATCH`) is split into further prompts. All prompts are queued at
  dispatch with `codex queue`, then the chat is opened once; Codex runs them one after another,
  each as its own turn. Only the first prompt calls `start`. A later prompt says "do not call
  `start` again" and names the session `start` returned; if the agent has lost it, it gives the
  dispatch code from the prompt as `scheduled_dispatch` instead of `session`, and Chamberlain finds
  the session that code started.

When the report stage begins, the reply to its first `next` carries a short digest of what the
pass did, read from the store (mail decided, replies held or sent, card changes and cards checked
and kept with their reasons, categories set, items left undecided with their handles, and what
waits for the owner), so the report does not depend on the agent remembering a long chat.

`next` with a `stage` offers only that stage's items. When the stage has nothing more, `next`
says it is complete and whether to end the turn (the next stage is already queued), go on, or keep
the report. An offered item still without a disposition is listed once more; after that it moves
to the report stage. Nothing is ever queued again from the harness. If a later turn never runs,
the report stage or the next pass picks up what is left, and the owner is told nothing. The owner's
own rules for a stage arrive when the stage first asks for work.

The private server route sends one turn per stage in order. Run now and Run again queue the same
stages. A rehearsal is one `codex exec` turn, so it works the stages in that turn. A pass of
several queued turns is settled as ended by the desktop only after its session has been quiet for
30 minutes; a turn that never runs otherwise holds the next pass back until the session idles out
(4 hours).

### Out-of-date tool servers

Codex's tool servers and the viewer keep running the code they started with. Each remembers the
checkout's Git HEAD at start (or, outside a Git checkout, the version and highest migration) and
the tick compares it with what is on disk. After an update the old process skips the tick's
maintenance (storage sweep, write maintenance, update check, review) so it cannot apply old rules
to a store the new code has changed, and logs once. `start` replies then carry a line telling the
agent that its app (Codex or Claude, as configured) needs restarting, and the viewer's front page
shows its own line saying the viewer must be started again. Restart the agent app and the viewer
after updating.

The viewer's front page also shows an upkeep line (open cards, how many were not checked for 7
or more days, and whether this week's events all have a category), worked out when a report is
prepared and kept, so the page never reads calendars to draw it.

## Opening the viewer

`chamberlain viewer` opens the viewer in your browser, already signed in (the token travels in
the address, never in output). A viewer that is already running is reused, not started twice.
With `viewer: open_on_start: true` in the profile, every agent session start (a scheduled pass,
a follow-up or a chat) opens it too; the viewer then keeps running after the session ends.
Live-test sessions never open it.

The open viewer flashes its title once per recently finished pass with new pending owner
requests. A gold dot stays visible while those requests are still waiting, for up to 24 hours
after the pass. Older requests remain in Needs you.

With `viewer.notify_owner_on_pass: true`, the Windows operator tick announces each finished
pass with new requests still waiting for you. The notification contains the schedule label
and count. It uses the built-in Windows PowerShell Start menu identity, with Chamberlain
attribution in the notification. The tick checks completed passes up to 24 hours old and
records its claim before giving each toast to Windows. Rehearsals and interactive sessions
do not produce these notifications.

## Installing the tick and the agent automations

```text
chamberlain schedule install [--every-minutes N]          show the plan
chamberlain schedule install --apply [--every-minutes N]  register it, then check it is there
chamberlain schedule uninstall [--apply]                  remove it
chamberlain schedule prompts                              the agent-app automation text
```

`install` without `--apply` changes nothing. With it:

- Windows: a hidden Task Scheduler task "Chamberlain tick" runs
  `pythonw.exe -m chamberlain.surface.cli --data <data root> tick --quiet` at sign-in and every N minutes
  (default: the profile's `tick.every_minutes`) and once before each pass, only while you are
  logged on, and skips a run while the last is still going. A task of that name is
  saved under `<data root>/backups/` and replaced.
- macOS: a LaunchAgent `~/Library/LaunchAgents/uk.chamberlain.tick.plist`, loaded with
  `launchctl`. An existing file is saved first.

`tick --quiet` prints nothing: under `pythonw` there is no console, and printing fails. Its exit
status is unchanged (10 when events wait and no session is active, else 0).

With the default automation mode, the tick records runs, syncs folders and raises reminders.
Create one automation per pass in your agent app with the text from `chamberlain schedule prompts`:
for each enabled schedule it prints the name, the time, the working folder (this checkout) and
the prompt. The prompt tells the agent to call `start` with purpose "scheduled" and
`scheduled_day` set to today's date in the profile's time zone, follow `next`, and keep the report
when `report.due` arrives.

A schedule applied for the first time records no run for a pass whose time today has already
gone, so switching mid-day does not produce earlier passes as due and then missed.
The first tick after upgrading starts tracking new history for each schedule. A schedule rule
change, pause or resume restarts that tracking for the affected schedule.

### Another agent, or doing it by hand

Any agent that can run a command can be woken from the tick. `chamberlain tick` (without
`--quiet`) prints JSON on stdout and exits with status 10 when work is waiting:

```text
chamberlain tick                  -> JSON on stdout, exit status 10 when work is waiting
for each entry in "due":
    start the agent with: "Do the <kind> pass. Call start with purpose scheduled and
                           scheduled_day <day>, then follow next."
```

The manual equivalents of `install`: on Windows,
`schtasks /Create /TN "Chamberlain tick" /SC MINUTE /MO 5 /TR "<pythonw> -m chamberlain.surface.cli --data <root> tick --quiet"`
(set "Run only when user is logged on" and "Do not start a new instance"); on macOS a plist with
`StartInterval` 300 running the same command. If the Mac was asleep at the pass time, the tick
after it wakes records the pass (or `missed` after six hours); nothing runs on a stale day.

## The viewer

The Chat panel can open its conversation in the Codex desktop app. If a queued message is
waiting for the app to pick it up, open the existing conversation from that link. The viewer
keeps the message queued as it waits for a response in the log.

For a scheduled morning chat, the viewer can identify the exact opening line in Desktop's
initial automation result when it belongs to the same thread, scheduled turn and automation
workspace. That result is used to identify the chat and stays out of the transcript in the viewer.

The tick discovers day chats once per profile day and archives verified chats after 14 days,
including chats that nobody opened in the viewer. After an offline gap, it checks up to the
preceding 28 days for newly discovered chats. Previously registered chats stay eligible for
archival after longer gaps.

Chat and Schedule show the operator tick's current dispatch problem, including an explicit
signed-out status from Codex. The report for a stopped pass uses Chamberlain's operation
ledger and links to the activity timeline when there is work to check.
The visible report follows pass updates while the viewer stays open. A missed pass appears
on its scheduled date even when there is no report text.

The next tick settles a dispatched pass when the exact Codex turn has ended and the session
has no live operation lease. A saved report takes precedence. The viewer offers **Run again**
only under the same write-ledger checks as a Schedule retry.

```text
chamberlain viewer            opens http://127.0.0.1:<random port>/ in your browser
chamberlain viewer --no-open  prints the address only; the page asks for the token
chamberlain viewer --print-url  opens nothing; prints a ready address with the token in its
                              fragment, for an agent's own browser (the default under Claude Code)
chamberlain viewer --browser  opens the system browser even under Claude Code
```

Under Claude Code (the `CLAUDECODE=1` environment variable) the command does not open the system
browser. It prints the ready address, and the agent opens it in the Claude app's built-in browser
pane if it has one, otherwise gives it to you. The token is in the address fragment as before, and
every token and Origin check is unchanged.

- It listens on 127.0.0.1 only, on a random port, and takes no option to change that.
- A new random token is made at every start. It is kept in memory and in `run/viewer.token` under
  your data root (its `run` folder is limited to your account, by an access list on Windows), and removed when the viewer stops. The
  command never prints it; the browser receives it in the address fragment, which is never sent
  over the connection, and the page removes it from the address bar at once. With `--no-open`,
  paste the contents of that file when the page asks.
- Every data request must carry the token, a POST must also carry the viewer's own origin and a
  JSON body, and the Host header must be the viewer's own. A refused request leaves an audit row.
- This stops an agent that only has the tools from confirming anything. It is not a sandbox: a
  process running as you can read the token file. (G-18 says so plainly.)
- Confirming a grant shows the exact text to be authorised and sends back the fingerprint of that
  text. If what is stored differs, nothing is granted (409) and you are asked to look again.
- The page loads nothing from the internet and builds every element as plain text.

Only a person confirms: standing grants, sends to someone not yet known, and inviting a new
stranger to an event (an address that is neither yours nor one you already write to, G-12a).
Other writes, including calendar changes on events that already have guests, follow your
configuration and need only your word in chat.

## Updates

The tag checker looks at the remote's tags at most once a day, only when the configuration passes
it a lister (`build_app(..., update_lister=git_tag_lister("origin"))`). It never pulls. When a
newer well-formed tag exists, the agent gets an `update.available` event to mention to you.

## Rehearse a pass

Use the real data root for the operator commands:

```text
chamberlain --data ROOT rehearsal start
chamberlain --data ROOT rehearsal run --pass NAME
chamberlain --data ROOT rehearsal summary
chamberlain --data ROOT rehearsal reset
chamberlain --data ROOT-rehearsal viewer
```

`run` creates the copy if needed and runs one enabled schedule on demand. Use the
name from the connection profile with `--pass`. Codex defaults to GPT-6.2 Sol at
medium effort and keeps its transcript in the copy's `run/` folder. The rehearsal reads the current
Thunderbird cache and the configured calendars. It records connector writes with
simulated receipts and keeps replies that need approval held in the copy. The summary
shows simulated writes, new actions, held replies and the written report. The
rehearsal viewer has its own loopback session and displays a Rehearsal banner.

The copy expires after 24 hours. Reset removes it earlier.
