"""Cards, actions and notes: bounded records that hold current state only.

Updating replaces fields; there is no
append and no history on the card (M-14).
"""

import sqlite3
from datetime import datetime
from typing import Literal

from chamberlain.domain.cards import card_over_cap, card_size
from chamberlain.domain.handles import HandleKind, new_handle
from chamberlain.domain.timefmt import parse, plus, ts
from chamberlain.limits import (
    ACTION_CHECK_DAYS,
    ACTION_OUTCOME_DAYS,
    ACTION_TITLE_MAX,
    CARD_GOAL_MAX,
    CARD_MAX_CHARS,
    CARD_MILESTONE_ACTIONS_MAX,
    CARD_OPEN_ACTIONS_MAX,
    CARD_OUTCOME_DAYS,
    CARD_RECOGNISE_MAX,
    CARD_RULES_MAX,
    CARD_TITLE_MAX,
    NOTE_MAX,
    NOTES_PER_ACTION_MAX,
    OUTCOME_MAX,
)
from chamberlain.memory import repo
from chamberlain.memory.artifacts import ArtifactService, card_cannot_hold
from chamberlain.memory.caps import NORMAL, Caps, caps_for, over_limit, status_of
from chamberlain.ports.clock import Clock
from chamberlain.runs.repo import running_pass_for_session
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.tools import ActionView, AskKind, CardView, NoteView
from chamberlain.store.db import transaction

ACTION_FINISHED = "That action is finished."


def card_closed(fix: str | None = None) -> ChamberlainError:
    return ChamberlainError(
        ErrorCode.REQUEST_INVALID, "That card is closed.", fix=fix, field="card"
    )


def _field_caps(caps: Caps) -> dict[str, int]:
    return {
        "title": CARD_TITLE_MAX,
        "goal": CARD_GOAL_MAX,
        "position": caps.position,
        "rules": CARD_RULES_MAX,
        "recognise": CARD_RECOGNISE_MAX,
    }


def _over(field: str, size: int, limit: int) -> ChamberlainError:
    whole = field == "card"
    return ChamberlainError(
        ErrorCode.CARD_OVER_CAP,
        over_limit("The card with its open actions" if whole else field, size, limit),
        fix="Compact the card: cut stale lines from the position, finish done actions and merge "
        "overlapping ones. Only if it truly needs the room, ask the owner for a larger card "
        "(op update with complex_reason)."
        if whole
        else f"Shorten {field} to {limit} characters; keep current facts only.",
        field=field,
    )


def _finished() -> ChamberlainError:
    return ChamberlainError(
        ErrorCode.REQUEST_INVALID,
        ACTION_FINISHED,
        fix="A finished action cannot change. Open the card for its open actions, or add one "
        "with op add_action.",
        field="action",
    )


def _complex_state(state: str | None) -> Literal["pending", "approved", "declined"] | None:
    if state == "pending" or state == "approved" or state == "declined":
        return state
    return None


def _comes_back(
    now: datetime, due_at: str | None, snooze_until: str | None, for_owner: bool
) -> str | None:
    """The snooze to store: without any date an action of the agent's own never comes back."""
    if due_at is None and snooze_until is None and not for_owner:
        return plus(now, days=ACTION_CHECK_DAYS)
    return snooze_until


class CardService:
    def __init__(self, db: sqlite3.Connection, clock: Clock) -> None:
        self._db = db
        self._clock = clock

    # --- reading ----------------------------------------------------------------

    def _view_within_cap(self, handle: str) -> CardView:
        """The card's view; over the card's size cap is an error (rolls the caller back)."""
        view = self.view(handle)
        limit = caps_for(self._db, handle).card
        if card_over_cap(view, limit):
            raise _over("card", card_size(view), limit)
        return view

    def view(self, handle: str) -> CardView:
        row = self._card(handle)
        actions = tuple(self.action_view(a) for a in repo.open_actions(self._db, handle))
        return CardView(
            handle=handle,
            title=str(row["title"]),
            goal=str(row["goal"]),
            position=str(row["position"]),
            rules=str(row["rules"]),
            recognise=str(row["recognise"]),
            state="open" if str(row["state"]) == "open" else "closed",
            version=int(row["version"]),
            over_cap=bool(row["over_cap"]),
            review_at=repo.opt(row, "review_at", parse),
            outcome=repo.opt(row, "outcome"),
            actions=actions,
            context=repo.card_context_artifact(self._db, handle, ts(self._clock.now())),
            complex=_complex_state(status_of(self._db, handle)),
        )

    def action_view(self, row: repo.Row) -> ActionView:
        notes = tuple(
            NoteView(handle=str(n["handle"]), text=str(n["text"]))
            for n in repo.notes_of(self._db, str(row["handle"]))
        )
        state = str(row["state"])
        return ActionView(
            handle=str(row["handle"]),
            card=str(row["card"]),
            title=str(row["title"]),
            state="open" if state == "open" else ("done" if state == "done" else "dropped"),
            due_at=repo.opt(row, "due_at", parse),
            snooze_until=repo.opt(row, "snooze_until", parse),
            important=bool(row["important"]),
            ask=row["ask"] if row["for_owner"] else None,
            permission_grant=repo.opt(row, "permission_grant"),
            outcome=repo.opt(row, "outcome"),
            notes=notes,
        )

    def _card(self, handle: str) -> repo.Row:
        row = repo.get_card(self._db, handle)
        if row is None:
            raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "No such card.")
        return row

    def _open_card(self, handle: str, expected_version: int | None) -> repo.Row:
        row = self._card(handle)
        if str(row["state"]) != "open":
            raise card_closed("Reopen the card first, then change it.")
        if expected_version is not None and expected_version != int(row["version"]):
            raise ChamberlainError(
                ErrorCode.CARD_VERSION_CONFLICT,
                f"The card is at version {row['version']}, not {expected_version}.",
            )
        return row

    def _action(self, handle: str) -> repo.Row:
        row = repo.get_action(self._db, handle)
        if row is None:
            raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "No such action.")
        return row

    def _open_action(self, action: str, expected_version: int | None) -> tuple[repo.Row, str]:
        """An open action of an open card, and that card's handle."""
        row = self._action(action)
        card = str(row["card"])
        self._open_card(card, expected_version)
        if str(row["state"]) != "open":
            raise _finished()
        return row, card

    # --- cards --------------------------------------------------------------------

    def create(
        self,
        *,
        title: str,
        goal: str = "",
        position: str = "",
        rules: str = "",
        recognise: str = "",
        review_at: str | None = None,
        imported: bool = False,
    ) -> CardView:
        """Create a card. An imported one over a cap is stored flagged (M-13)."""
        fields = {
            "title": title,
            "goal": goal,
            "position": position,
            "rules": rules,
            "recognise": recognise,
        }
        flagged = self._fields_over(fields, NORMAL)
        if flagged and not imported:
            name, size, limit = flagged[0]
            raise _over(name, size, limit)
        handle = new_handle(HandleKind.CARD)
        now = self._clock.now()
        draft = CardView(
            handle=handle,
            title=title,
            goal=goal,
            position=position,
            rules=rules,
            recognise=recognise,
            state="open",
            version=1,
            review_at=None if review_at is None else parse(review_at),
        )
        over = bool(flagged) or card_over_cap(draft)
        if over and not imported:
            raise _over("card", card_size(draft), CARD_MAX_CHARS)
        with transaction(self._db):
            repo.insert_card(
                self._db,
                handle=handle,
                title=title,
                goal=goal,
                position=position,
                rules=rules,
                recognise=recognise,
                over_cap=over,
                review_at=ts(now) if over else review_at,
                now=ts(now),
            )
        return self.view(handle)

    def update(
        self,
        handle: str,
        expected_version: int | None,
        fields: dict[str, str | None],
        *,
        review_at: str | None = None,
        set_review: bool = False,
    ) -> CardView:
        """Replace the named fields. A card flagged over cap must come under (M-13)."""
        now = self._clock.now()
        with transaction(self._db):
            row = self._open_card(handle, expected_version)
            caps = caps_for(self._db, handle)
            merged = {name: str(row[name]) for name in _field_caps(caps)}
            for name, value in fields.items():
                if value is not None:
                    merged[name] = value
            flagged = self._fields_over(merged, caps)
            if flagged:
                name, size, limit = flagged[0]
                raise _over(name, size, limit)
            repo.update_card(
                self._db,
                handle=handle,
                title=merged["title"],
                goal=merged["goal"],
                position=merged["position"],
                rules=merged["rules"],
                recognise=merged["recognise"],
                over_cap=False,
                review_at=review_at if set_review else repo.opt(row, "review_at"),
                now=ts(now),
            )
            view = self.view(handle)
            if card_over_cap(view, caps.card):
                raise _over("card", card_size(view), caps.card)
        return view

    def link(self, handle: str, expected_version: int | None, ref: str) -> CardView:
        """Link a known message or calendar event to an open card."""
        now = ts(self._clock.now())
        with transaction(self._db):
            self._open_card(handle, expected_version)
            row = repo.get(self._db, "refs", ref)
            if row is None:
                raise ChamberlainError(
                    ErrorCode.REQUEST_UNKNOWN_HANDLE,
                    "That item is no longer known. Find it again before linking it.",
                    field="ref",
                )
            kind = str(row["kind"])
            if kind not in {"message", "calendar_event"}:
                raise ChamberlainError(
                    ErrorCode.REQUEST_WRONG_KIND, "Link a message or a calendar event.", field="ref"
                )
            if repo.link_card(
                self._db,
                handle,
                ref,
                repo.opt(row, "internet_message_id") if kind == "message" else None,
                now,
                event_id=str(row["locator"]) if kind == "calendar_event" else None,
            ):
                repo.bump_card_links(self._db, handle, now)
            return self.view(handle)

    def unlink(self, handle: str, expected_version: int | None, ref: str) -> CardView:
        """Remove the link while leaving the item and any other card's links intact."""
        now = ts(self._clock.now())
        with transaction(self._db):
            self._open_card(handle, expected_version)
            if repo.unlink_card(self._db, handle, ref):
                repo.bump_card_links(self._db, handle, now)
            return self.view(handle)

    def close(self, handle: str, expected_version: int | None, outcome: str) -> CardView:
        """Compact to the outcome line and delete everything the card held (lifetime table)."""
        now = self._clock.now()
        with transaction(self._db):
            self._open_card(handle, expected_version)
            outcome = self._outcome(outcome)
            actions = repo.action_handles(self._db, handle, open_only=False)
            for action in repo.action_handles(self._db, handle, open_only=True):
                repo.end_action(
                    self._db,
                    action,
                    "dropped",
                    "Closed with the card.",
                    ts(now),
                    plus(now, days=ACTION_OUTCOME_DAYS),
                )
            repo.release_all_of(self._db, "evidence_refs", [handle, *actions])
            self._release_owned([*actions, handle])
            repo.delete(self._db, "complex_cards", "card", handle)
            repo.delete_unreferenced_evidence(self._db)
            repo.delete(self._db, "card_links", "card", handle)
            repo.close_card(self._db, handle, outcome, ts(now), plus(now, days=CARD_OUTCOME_DAYS))
        return self.view(handle)

    def check(self, handle: str, expected_version: int | None) -> CardView:
        """Record a rotation decision to keep the card as it is: it counts as checked now."""
        with transaction(self._db):
            self._open_card(handle, expected_version)
            repo.mark_card_checked(self._db, handle, ts(self._clock.now()))
        return self.view(handle)

    def reopen(self, handle: str, expected_version: int | None) -> CardView:
        """A reopened card starts empty: nothing cached comes back (lifetime table)."""
        row = self._card(handle)
        if str(row["state"]) != "closed":
            raise ChamberlainError(ErrorCode.REQUEST_INVALID, "That card is already open.")
        if expected_version is not None and expected_version != int(row["version"]):
            raise ChamberlainError(ErrorCode.CARD_VERSION_CONFLICT, "The card has changed.")
        with transaction(self._db):
            repo.reopen_card(self._db, handle, ts(self._clock.now()))
        return self.view(handle)

    # --- actions -----------------------------------------------------------------------

    def add_action(
        self,
        card: str,
        expected_version: int | None,
        *,
        title: str,
        due_at: str | None,
        snooze_until: str | None,
        important: bool = False,
        for_owner: bool = False,
        ask: AskKind = "question",
        permission_grant: str | None = None,
        owner_ask_session: str | None = None,
    ) -> CardView:
        self._open_card(card, expected_version)
        if len(title) > ACTION_TITLE_MAX:
            raise ChamberlainError(
                ErrorCode.CARD_OVER_CAP,
                "The action title is too long.",
                fix=f"Shorten the action title to {ACTION_TITLE_MAX} characters.",
                field="title",
            )
        # An important appointment keeps one reminder action per milestone; those count apart.
        open_rows = repo.open_actions(self._db, card)
        milestones = sum(1 for row in open_rows if row["important"])
        limit_here, used = (
            (CARD_MILESTONE_ACTIONS_MAX, milestones)
            if important
            else (CARD_OPEN_ACTIONS_MAX, len(open_rows) - milestones)
        )
        kind = "reminder " if important else ""
        if used >= limit_here:
            raise ChamberlainError(
                ErrorCode.CARD_OVER_CAP,
                f"The card already has {limit_here} open {kind}actions.",
                fix="Finish or merge an open action before adding another.",
                field="actions",
            )
        now = self._clock.now()
        with transaction(self._db):
            repo.insert_action(
                self._db,
                handle=new_handle(HandleKind.ACTION),
                card=card,
                title=title,
                due_at=due_at,
                snooze_until=_comes_back(now, due_at, snooze_until, for_owner),
                now=ts(now),
                important=important,
                for_owner=for_owner,
                ask=ask,
                permission_grant=permission_grant,
                owner_ask_run=running_pass_for_session(self._db, owner_ask_session),
            )
            repo.bump_card(self._db, card, ts(now))
            view = self._view_within_cap(card)
        return view

    def update_action(
        self,
        action: str,
        expected_version: int | None,
        *,
        title: str | None,
        due_at: str | None,
        snooze_until: str | None,
        set_due: bool,
        set_snooze: bool,
        important: bool | None = None,
        for_owner: bool | None = None,
        ask: AskKind | None = None,
        owner_ask_session: str | None = None,
    ) -> CardView:
        """Replace the named fields of an open action; None leaves one as it is."""
        row, card = self._open_action(action, expected_version)
        if row["permission_grant"] is not None and (for_owner is False or important):
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID, "A permission suggestion is a decision for the owner."
            )
        now = self._clock.now()
        due_at = due_at if set_due else row["due_at"]
        snooze_until = snooze_until if set_snooze else row["snooze_until"]
        waiting = bool(row["for_owner"]) if for_owner is None else for_owner
        with transaction(self._db):
            repo.update_action(
                self._db,
                handle=action,
                title=title if title is not None else str(row["title"]),
                due_at=due_at,
                snooze_until=_comes_back(now, due_at, snooze_until, waiting),
                now=ts(now),
                important=important,
                for_owner=for_owner,
                ask=ask,
                owner_ask_run=running_pass_for_session(self._db, owner_ask_session),
            )
            repo.bump_card(self._db, card, ts(now))
            view = self._view_within_cap(card)
        return view

    def review_action(
        self, action: str, expected_version: int | None, artifacts: ArtifactService
    ) -> CardView:
        """Renew artifacts after the agent has reviewed an open action."""
        with transaction(self._db):
            _, card = self._open_action(action, expected_version)
            artifacts.renew_for_action(action)
            return self.view(card)

    def finish_action(self, action: str, expected_version: int | None, outcome: str) -> CardView:
        """Finish: notes deleted, holds released, outcome line kept 90 days.

        Every finish needs an outcome; for an action waiting for the owner it records their
        answer or decision."""
        _, card = self._open_action(action, expected_version)
        outcome = self._outcome(outcome)
        now = self._clock.now()
        with transaction(self._db):
            repo.end_action(
                self._db, action, "done", outcome, ts(now), plus(now, days=ACTION_OUTCOME_DAYS)
            )
            repo.release_all_of(self._db, "evidence_refs", [action])
            self._release_owned([action])
            repo.delete_unreferenced_evidence(self._db)
            repo.bump_card(self._db, card, ts(now))
        return self.view(card)

    def move_action(self, action: str, target: str, expected_version: int | None) -> CardView:
        """Move an open action to another open card, keeping its handle, dates, notes and holds.

        Merge is move then close the old card; split is a new card then move. Returns the target."""
        row = self._action(action)
        source = str(row["card"])
        if str(row["state"]) != "open":
            raise _finished()
        if source == target:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID, "The action is already on that card.", field="card"
            )
        self._open_card(target, expected_version)
        if repo.live_grant_for_action(self._db, action) is not None:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID,
                "A draft or permission held for the owner is tied to this action's card.",
                fix="Finish or withdraw it first, then move the action.",
                field="action",
            )
        now = self._clock.now()
        with transaction(self._db):
            open_rows = repo.open_actions(self._db, target)
            milestones = sum(1 for r in open_rows if r["important"])
            limit_here, used = (
                (CARD_MILESTONE_ACTIONS_MAX, milestones)
                if row["important"]
                else (CARD_OPEN_ACTIONS_MAX, len(open_rows) - milestones)
            )
            if used >= limit_here:
                raise ChamberlainError(
                    ErrorCode.CARD_OVER_CAP,
                    f"The target card already has {limit_here} open actions of this kind.",
                    fix="Finish an open action on the target card first.",
                    field="actions",
                )
            repo.move_action(self._db, action, target, ts(now))
            repo.bump_card(self._db, source, ts(now))
            repo.bump_card(self._db, target, ts(now))
            view = self._view_within_cap(target)
        return view

    def _release_owned(self, actions: list[str]) -> None:
        """Notes go with their actions; artifacts they held are released (M-10)."""
        for action in actions:
            repo.delete(self._db, "notes", "action", action)
        for artifact in repo.remove_holds_of(self._db, actions):
            repo.release_if_unheld(self._db, artifact)

    @staticmethod
    def _outcome(outcome: str) -> str:
        if len(outcome) > OUTCOME_MAX:
            raise ChamberlainError(
                ErrorCode.CARD_OVER_CAP,
                "The outcome line is too long.",
                fix=f"Shorten the outcome to {OUTCOME_MAX} characters.",
                field="outcome",
            )
        return outcome

    @staticmethod
    def _fields_over(fields: dict[str, str], caps: Caps) -> list[tuple[str, int, int]]:
        return [
            (name, len(fields[name]), limit)
            for name, limit in _field_caps(caps).items()
            if len(fields[name]) > limit
        ]

    # --- notes ---------------------------------------------------------------------------

    def add_note(self, action: str, text: str) -> str:
        """A note belongs to one open action and dies with it (T-10)."""
        row = repo.get_action(self._db, action)
        if row is None:
            if repo.get_card(self._db, action) is not None:
                raise card_cannot_hold(self._db, action)
            raise ChamberlainError(
                ErrorCode.ARTIFACT_NO_OWNER,
                "A note belongs to an open action.",
                fix="Give the act_ handle of an open action as owner.",
                field="owner",
            )
        if str(row["state"]) != "open":
            raise ChamberlainError(
                ErrorCode.ARTIFACT_OWNER_ENDED, "That action has finished.", field="owner"
            )
        if len(text) > NOTE_MAX:
            raise ChamberlainError(
                ErrorCode.NOTE_OVER_CAP,
                over_limit("The note", len(text), NOTE_MAX),
                fix=f"Shorten the note to {NOTE_MAX} characters.",
                field="text",
            )
        if len(repo.notes_of(self._db, action)) >= NOTES_PER_ACTION_MAX:
            raise ChamberlainError(
                ErrorCode.NOTE_OVER_CAP,
                f"The action already has {NOTES_PER_ACTION_MAX} notes.",
                fix="Forget an older note on this action, then add the new one.",
                field="owner",
            )
        handle = new_handle(HandleKind.NOTE)
        with transaction(self._db):
            repo.insert_note(self._db, handle, action, text, ts(self._clock.now()))
        return handle

    def forget_note(self, handle: str) -> bool:
        with transaction(self._db):
            return repo.delete(self._db, "notes", "handle", handle) > 0
