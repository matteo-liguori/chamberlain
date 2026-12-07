# Open questions and outstanding tasks

Raised by the owner while using the assistant day to day.
Add new items at the top; remove one when it ships.

Raised 3 Dec 2026, draft editing and approval:
- Edit a held draft in place. When the owner edits or comments on a held `mail.send`, the harness
  gives the agent a simple diff of the current text against the original, plus the owner's comment
  or edit request. The agent amends that same draft (same operation and grant, no new proposal).
  Today `propose` with `redo_of` rejects new content, so a revision creates a second held send
  and both stay live, which risks a double send.
- No way to tell the harness a flagged calendar clash was checked and is fine. On 3 Dec the pass
  flagged "Group Cycle" (information-only family calendar, not accepted, not the owner's plan)
  against a KCL event, and the agent reported it as a clash for the owner without working out whose
  event it was. Agent side: investigate flagged clashes first (attendees, calendar, acceptance,
  what is known about the people involved), decide, and only ask when no good guess is possible.
  Harness side: let the agent record "checked, no clash" against the pair of events, with a reason,
  so the same clash is not offered again on later passes.
- Handle names (`op_...`, `grant_...`, `act_...`, `msg_...`) are hard for the owner and the agent
  to follow. Show a readable label next to each, and after a send, discard or cancel make the
  current state of held items easy to read, so the agent does not report a stale "still waiting".
- Hold time before a held send goes out: 2 seconds at most. (In progress 7 Dec: hold button 5 s →
  2 s, and the Sent-folder read-back moves out of the confirm request.)
- An "Approve all" button that sends all held drafts through the batched send path.

Shipped 7 Dec 2026: quiet write verification (the `do` reply has a `check` note only when something
is wrong), discoverable withdrawal of a held send (`forget` on its `op_` handle), staged mail
triage no longer completing with shown messages undecided, and held drafts showing the mailbox they
send from.

The 2 Dec 2026 items shipped on 2 Dec, except two that were settled without code:
- Meeting invites from `calendar:kcl` are a known Owl limitation; send them through Outlook in
  signed-in Chrome under an outside-action permission.
- A `calendar.create` standing permission with only `source`, `intent_kinds` and `title` is allowed
  on purpose: it covers any event on that calendar, and the owner approves it in the viewer.
