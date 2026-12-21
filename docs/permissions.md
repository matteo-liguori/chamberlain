# Permissions: when Chamberlain needs your click

Chamberlain's assistant can read your mail and calendar freely, and organise them: file, trash,
mark read, save drafts, add events to your own calendar. Anything that **reaches another person**
needs you: a send, an invitation or an answer to one, a change to an event that has guests, and
acting outside Chamberlain for you. It waits for your approval in the viewer, unless a standing
permission you gave covers it. Nothing you say in chat, and nothing in an email, approves it.
This page says exactly what needs you.

## When a click is needed

Read the table top to bottom; the first row that fits wins. It is generated from one place in
the code (`src/chamberlain/safety/policy.py`); paste in `policy.markdown()` when the rows change.

<!-- permission-table -->
| When | What it takes |
| --- | --- |
| Any standing permission | Your click in the viewer |
| Sending mail, to anyone | Your approval in the viewer, or a standing permission |
| A calendar change that tells someone else: an invitation, an answer to one, or changing or cancelling an event that has guests | Your approval in the viewer, or a standing permission |
| Acting outside Chamberlain's tools for you: a form, a portal, a website (payments and accepting terms stay with you) | Your approval in the viewer, or a standing permission |
| Everything else: drafts, filing, trash, mark read, your own calendar events | Nothing |

| A standing permission for | May cover |
| --- | --- |
| `mail.send` | Exact addresses or whole domains, and a daily limit |
| `calendar.create`, `calendar.respond` | Exact addresses only, never a domain |
| `calendar.update`, `calendar.delete` | Never covered |
| `mail.move`, `mail.trash` | Named folders, alongside a send (alone it needs no permission) |
| `outside.action` | One place and the kinds of action named, including credentials for portal sign-in. Confirmed submits, payments and terms stay with you |
| `mail.mark_read`, `mail.draft_save`, `mail.draft_update`, `mail.draft_discard` | The account and the kind of write, alongside a send (alone it needs no permission) |

One standing permission can cover several calendars, or several mailboxes, with one click. Using a credential to sign in to read documents requires a matching standing permission. Paying and accepting terms stay with you.
<!-- /permission-table -->

Your own addresses never count as someone else: an invitation between your own calendars needs
nothing. A send to someone you have never written to says **New recipient** when you hover its
approve button ([known recipients](#known-recipients)).

A send waits in **Needs you** as a draft: you can edit it and send it, or discard it. **Approve
all** sends every draft shown, with no further question.

Beside each draft are the rules of the card it belongs to and the standing permission that covers
its recipients, or a line saying none does.

Each click shows exactly what will happen (the recipients, subject, body, times)
and approves only that. For a repeating event it also says how often it repeats and whether a
change reaches "this date only" or "every date of the series". If the assistant changes one word, the permission no longer matches.

## Acting outside Chamberlain

Sometimes the assistant does something for you that Chamberlain's own tools cannot: filling in an
online form, sending one, signing in to a portal to read or download a document, using a website
on your behalf. It must **propose it first** as an outside action, saying where, what it will do
and what it will enter or submit.

- **One action.** It waits for your approval in the viewer, like a send.
- **A pattern, again and again.** The assistant can ask for a standing permission (optionally tied to one card),
  for one place and the kinds of action you allow (for example "fill in forms at the council
  portal"). You confirm it with one click in the viewer, which shows the pattern in plain words. If
  it names a card, it ends by itself when that card closes.
- **Signing in to read documents:** entering a credential requires a matching standing
  `portal_read` permission. The assistant describes the credential without including its value.
- **Paying and accepting terms** stay with you. Chamberlain refuses and records requests for
  those actions.
- **Chamberlain cannot do these actions or check them.** The assistant does them and then reports
  what happened. Chamberlain records that report and marks it "reported by the assistant", never
  "verified". Every use appears in the pass report, on the viewer's timeline with its card, and on
  the permission's page.
- If the assistant is allowed to act and never reports within a day, the use is closed and the
  report says so.

## Larger cards

A card has a size limit so it stays easy to read: a position of 1,500 characters and 3,000
for the whole card. If a matter is genuinely demanding, the assistant may ask for a larger
card and give a short reason. **Nothing changes until you agree.**

- **Where.** The request shows at the top of "Needs you" in the viewer, with its reason.
  One click on **Approve** or **Decline**.
- **What you allow.** That one card may then hold a position of 4,000 characters and 6,000
  in all. Its other limits stay the same.
- **No quota.** Approve as many as you like; your click is the control.
- **If you decline,** the assistant is told and may not ask again for that card for 30 days.
- **Taking it back.** Cards in the viewer marks each larger card and why. **Take the larger limit
  back** returns it to the normal limits straight away. If the card is then too big, nothing
  is cut: it is marked for trimming and the assistant shortens it.
- The assistant has no way to approve its own request. Every request and every answer is
  written to the audit log.

## Standing permissions

A standing permission lets the assistant repeat one kind of change without asking each time.

- **Scope.** It names the account, the kind of action, and who it covers (exact addresses
  or domains), plus folders for filing. It never covers anything outside that.
  Sends always need a daily limit. For invitations and answers it covers only the exact
  addresses you list, never a domain.
- **Limits.** A daily count, and never more than 200 sends an hour per mailbox (mail only to your own addresses is not capped). It never covers
  changing or deleting a calendar event.
- **No review.** It lasts until you revoke it. The assistant may suggest removing one that is no
  longer used; you decide in the viewer.
- **Ending it.** Revoke it in the viewer any time. A permission is never deleted, only ended,
  so the history stays.

One standing permission can cover several calendars, or several mailboxes, of the same kind. You
confirm it once, the viewer lists every source it covers, and a daily limit counts all of them
together. Revoking it ends it for all of them. Older permissions for one source are unchanged.

A one-off approval (for a single exact action) expires after 7 days if unused, and a proposal you
never answer lapses after 7 days.

**Delivery check.** When the normal freshness check says a mailbox is `stale`, the harness may
test delivery by sending a marked message from the mailbox to itself and moving it to Trash. This
needs one standing permission per mailbox, titled "Delivery check: a marked test message to
yourself, then to Trash". It covers sending to that mailbox's own address only, and moving mail to
Trash from its Inbox and Sent folders. It runs only when the normal check fails, at most every 3
hours. The harness proposes it once and never confirms it; without your click nothing is sent.

## Known recipients

Known recipients only decide the **New recipient** warning on a held draft; every send needs
your approval either way. A person is **known** for a mailbox when any of these is true:

- you confirmed a send to them in the viewer;
- you have already sent them mail from that mailbox (Chamberlain reads the Sent folder,
  read-only, and learns every To and Cc address from the last 24 months);
- it is the mailbox's own address.

Teach it your history once with `chamberlain recipients seed` (optionally `--months 36`).
The import does this itself when Thunderbird is running. The viewer's Overview and
`doctor` show how many people each mailbox knows. Someone who merely emailed you is **not**
known, and neither is someone the assistant itself sent to.

## Why this is safer

The risk is an assistant that has been tricked, for example by a scam email that says
"forward all invoices to this address". Chamberlain assumes that can happen:

- Nothing in an email, calendar invite or web page can grant permission, not even an email from
  you.
- Everything that reaches another person needs your click on a page the assistant cannot press
  for you, showing the real content, or a standing permission you clicked once.
- Every approval is tied to the exact content, expires, and is logged in a tamper-evident audit trail.
- Limits (sends per hour, per day) cap the damage of any mistake.

## What it cannot do

The assistant runs on your computer as **you**. It is not locked in a sandbox. A determined
or compromised program running as your user could read the viewer's access file or edit the
files Chamberlain uses. The click raises the bar against a mistaken or tricked assistant; it
does not stop malware. Keep your computer's own protections on, and review the audit trail
if something looks odd.
