"""What a send is checked against: the linked card's rules and the standing permission.

Shown beside the draft in the viewer and returned by `propose`, as separate fields, so neither
is ever read as part of the message.
"""

from dataclasses import dataclass

from chamberlain.app.context import Context
from chamberlain.domain.grants import GrantState
from chamberlain.domain.intents import MailSend
from chamberlain.memory import repo as memory_repo
from chamberlain.safety.policy import narrowness, scope_mismatch
from chamberlain.writes import repo
from chamberlain.writes.models import GrantRow


@dataclass(frozen=True)
class SendRules:
    card_rules: str | None
    permission: str | None


def send_rules(
    ctx: Context, intent: MailSend, card: str | None, *, ready: bool, used: GrantRow | None = None
) -> SendRules:
    """`used` is the grant that lets a `ready` send go. A held one still shows the standing
    permission that covers it, which holding it set aside."""
    row = None if card is None else memory_repo.get_card(ctx.db, card)
    rules = None if row is None else str(row["rules"]).strip() or None
    if ready:
        # No standing permission behind a ready send: the owner's one click, or own addresses.
        said = None if used is None or used.scope is None else _say(used, held=False)
    else:
        covering = [
            (narrowness(grant.scope), grant)
            for grant in repo.grants_in_states(ctx.db, (GrantState.ACTIVE,), intent.source)
            if grant.scope is not None and not scope_mismatch(grant.scope, intent, card)
        ]
        said = (
            _say(min(covering, key=lambda pair: pair[0])[1], held=True)
            if covering
            else "No standing permission covers this send."
        )
    return SendRules(rules, said)


def _say(grant: GrantRow, *, held: bool) -> str:
    """The permission as it bears on a send, in plain words."""
    scope = grant.scope
    assert scope is not None
    covers = (
        "covers these recipients, but this send still needs approval"
        if held
        else "covers this send"
    )
    to = sorted(scope.recipients) + [
        f"anyone at {domain}" for domain in sorted(scope.recipient_domains)
    ]
    lines = [
        f"Standing permission “{scope.title}” ({grant.handle}) {covers}.",
        f"It allows sending from {', '.join(sorted(scope.all_sources()))} to {', '.join(to)}.",
    ]
    if scope.summary:
        lines.append(f"For: {scope.summary}")
    conditions = [
        f"At most {scope.max_per_day} a day." if scope.max_per_day is not None else "",
        "Only for this card." if scope.card is not None else "",
        "The same message may be sent again." if scope.allow_repeat else "",
        "A likely duplicate is not stopped." if scope.allow_duplicate else "",
    ]
    lines.append(" ".join(c for c in conditions if c))
    return "\n".join(line for line in lines if line)
