# Open questions and outstanding tasks

Raised by the owner while using the assistant day to day.
Add new items at the top; remove one when it ships.

Shipped 21 Dec 2026:
- Send previews, in the viewer and in the `propose` reply, show the linked card's rules and the
  standing permission that covers the send, or that none does. Guidance asks the assistant to
  check every sentence and attachment against them and what the recipient needs, and cut the rest.

Shipped 13 Dec 2026:
- Test activity stays out of routine passes: daily operation skips live-test mail that lands in
  real mailboxes and the test mailbox's held older mail (no more stale item or doctor warning
  for it), and the doubled-Sent check ignores test and delivery-check mail. The live test still
  sees all of it.
- From the agent's real passes: `mail.move` accepts `folder`; a missing or unknown intent field
  names what that kind takes; an over-full card is told to compact first, then to ask for a
  larger one.

Shipped 7 Dec 2026:
- Calendar: the harness suggests likely duplicate entries alongside its clash checks; the agent
  records "same" (the viewer shows one item, the source entries are untouched) or "checked, no
  clash" (the pair is not flagged again) with `keep` kind `pair`, undone with `forget`. Events the
  owner hasn't accepted, or from a calendar set to `commitments: false`, have a dotted outline.
- Held drafts: edited in place by the agent (`propose` with `replaces`) or the owner, keeping the
  same `op_`/`grant_` handles; an "Approve all" button; titles next to handles; withdrawing a held
  send drops it from the waiting list.
- Quiet write verification, discoverable withdrawal of a held send, staged mail triage no longer
  completing with shown messages undecided, held drafts showing the mailbox they send from, and a
  2-second hold before a held send goes out.

Settled without code:
- Meeting invites from `calendar:kcl` are a known Owl limitation; send them through Outlook in
  signed-in Chrome when the owner asks (on its own, under a standing permission).
- A `calendar.create` standing permission with only `source`, `intent_kinds` and `title` is allowed
  on purpose: it covers any event on that calendar, and the owner approves it in the viewer.
