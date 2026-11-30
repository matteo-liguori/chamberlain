"""What this pass did, from the store, for the report stage to start from.

Contract: docs/contracts/07-attention.md (A-42). A long pass loses what it did early on, so when the
report stage begins `next` carries this short digest: mail decided, replies held and sends made,
card changes, calendar categories given, items left undecided or rolled over, and what waits for
the owner. It is read from rows the session wrote, never from the agent's memory, and it is
bounded (`DIGEST_MAX_CHARS`). Handles and counts only for things the owner has not seen; no
calendar titles (E-8).
"""

from chamberlain.app.context import Context
from chamberlain.attention import repo as attention_repo
from chamberlain.domain.actors import agent_actor
from chamberlain.domain.events import NOT_AGENT_HANDLEABLE
from chamberlain.limits import DIGEST_MAX_CHARS
from chamberlain.runs import facts as run_facts
from chamberlain.runs import report_repo as repo
from chamberlain.runs import stages as st
from chamberlain.runs.plan import report_zone
from chamberlain.store.migrate import stamp

LINE_MAX = 200
SHOWN = 4
"""How many named examples a line gives before it says `and N more`."""
_SKIPPED = st.BOOKKEEPING | {kind.value for kind in NOT_AGENT_HANDLEABLE} | {"mail.new_unmatched"}
_HEADER = "What this pass did, from the store (use it with the report guide; it is not the report):"


def _clip(text: str, cap: int = LINE_MAX) -> str:
    squeezed = " ".join(text.split())
    return squeezed if len(squeezed) <= cap else squeezed[: cap - 1] + "…"


def _named(items: list[str]) -> str:
    more = len(items) - SHOWN
    return ", ".join(items[:SHOWN]) + (f" and {more} more" if more > 0 else "")


def _mail(ctx: Context, session: str) -> list[str]:
    decided = repo.session_mail_decisions(ctx.db, session)
    left = repo.session_undecided_mail(ctx.db, session)
    lines: list[str] = []
    if decided:
        words = {"handled": "filed or handled", "linked": "linked to a card"}
        parts = [
            f"{n} {words.get(k, k)}" for k, n in sorted(decided.items(), key=lambda kv: -kv[1])
        ]
        text = f"Mail: {sum(decided.values())} decided ({', '.join(parts)})"
        cards = repo.session_linked_cards(ctx.db, session, SHOWN)
        if cards:
            text += "; most linked to " + ", ".join(
                f"{_clip(title, 40)} ({handle}, {n})" for handle, title, n in cards
            )
        lines.append(text + ".")
    if left:
        lines.append(f"Mail: {left} message(s) shown to you still have no decision.")
    return lines


def _writes(ctx: Context, since: str) -> list[str]:
    lines = [
        _clip(line.removeprefix("This pass — "), 140)
        for line in run_facts.change_lines(ctx, since, report_zone(ctx))[: SHOWN + 1]
    ]
    held = repo.held_sends_since(ctx.db, since)
    if held:
        lines.append(f"{held} reply draft(s) held for the owner to confirm; none sent.")
    return lines


def _outcome(card: repo.CardTouch) -> str:
    return f": {_clip(card.outcome, 40)}" if card.change == "closed" and card.outcome else ""


def _cards(ctx: Context, session: str, since: str) -> list[str]:
    touched = repo.cards_touched_since(ctx.db, since)
    kept = repo.session_cards_kept(ctx.db, agent_actor(session))
    lines: list[str] = []
    for change in ("created", "updated", "closed"):
        found = [c for c in touched if c.change == change]
        if found:
            names = [f"{_clip(c.title, 36)} ({c.handle}{_outcome(c)})" for c in found]
            lines.append(f"Cards {change}: {len(found)} — {_named(names)}.")
    if kept:
        names = [f"{_clip(t, 30)} ({h}): {_clip(why.rstrip('.'), 50)}" for h, t, why in kept]
        lines.append(f"Cards checked and kept as they were: {len(kept)} — {_named(names)}.")
    return lines


def _labels(ctx: Context, since: str) -> list[str]:
    labels = repo.labels_set_since(ctx.db, since)
    if not labels:
        return []
    parts = ", ".join(f"{category} {n}" for category, n in labels.items())
    return [f"Calendar categories set: {sum(labels.values())} ({parts})."]


def _left_open(ctx: Context, session: str) -> list[str]:
    by_kind: dict[str, list[str]] = {}
    for event, rolled in attention_repo.session_left_open(ctx.db, session):
        kind = event.kind.value
        if kind not in _SKIPPED:
            by_kind.setdefault(kind, []).append(event.handle + (" (rolled over)" if rolled else ""))
    if not by_kind:
        return []
    total = sum(len(handles) for handles in by_kind.values())
    groups = "; ".join(
        f"{st.kind_name(kind)}: {_named(handles)}"
        for kind, handles in sorted(by_kind.items(), key=lambda kv: -len(kv[1]))
    )
    return [f"Left undecided: {total} ({groups}). Say so in the report; they stay open."]


def _waiting(ctx: Context) -> list[str]:
    asks = repo.waiting_for_owner(ctx.db, stamp(ctx.clock))
    if not asks:
        return []
    names = [f"{_clip(a.card_title, 30)}: {_clip(a.title, 50)} ({a.action})" for a in asks]
    return [f"Waiting for the owner: {len(asks)} — {_named(names)}."]


def build(ctx: Context, session: str) -> str | None:
    """The digest, or None when the session is not known."""
    row = attention_repo.get_session(ctx.db, session)
    if row is None:
        return None
    since = row.started_at
    lines = [
        *_mail(ctx, session),
        *_writes(ctx, since),
        *_cards(ctx, session, since),
        *_labels(ctx, since),
        *_left_open(ctx, session),
        *_waiting(ctx),
    ] or ["Nothing recorded yet in the store."]
    text = "\n".join([_HEADER, *(f"- {_clip(line)}" for line in lines)])
    return text if len(text) <= DIGEST_MAX_CHARS else text[: DIGEST_MAX_CHARS - 1] + "…"
