"""Typed Thunderbird write plans. Each shape dispatches once and reconciles from copy facts."""

from collections.abc import Iterable, Mapping
from typing import Final, Literal

from pydantic import Field

from chamberlain.connectors.thunderbird import protocol
from chamberlain.connectors.thunderbird.client import CODE_MAP
from chamberlain.connectors.thunderbird.frames import CHUNK_BYTES
from chamberlain.connectors.thunderbird.identity import (
    encode_locator,
    normalise_body,
    parse_address,
)
from chamberlain.connectors.thunderbird.mail_reads import (
    MailReads,
    ThunderbirdBinding,
    milliseconds,
)
from chamberlain.connectors.thunderbird.protocol import (
    AttachmentSpec,
    BridgeErrorCode,
    Command,
    Fingerprint,
    Header,
    MessageRef,
)
from chamberlain.domain.canonical import sha256_bytes
from chamberlain.domain.intents import IntentKind
from chamberlain.domain.mail import bare, normalise_subject
from chamberlain.domain.operations import (
    DispatchOutcome,
    DispatchResult,
    ItemResult,
    Prepared,
    ProviderReceipt,
    ReconcileResult,
    ReconcileStatus,
    Verification,
)
from chamberlain.schema.base import Model
from chamberlain.schema.errors import ChamberlainError, ErrorCode

_K = IntentKind
DIALOG_ANSWERED: Final = "thunderbird_dialog_answered"
"""Thunderbird asked something on the composer and the add-on answered it at once (safe button)."""
DISPLAY_ONLY_REF: Final = "_display_only"
"""Reserved key in `refs`: leave a saved draft's composer open (R8) until the intent has a field."""

_PRE_MUTATION_ITEM_CODES: Final = frozenset(
    {
        protocol.BridgeErrorCode.NOT_FOUND,
        protocol.BridgeErrorCode.AMBIGUOUS,
        protocol.BridgeErrorCode.ACCOUNT_MISMATCH,
        protocol.BridgeErrorCode.TIMEOUT,
        protocol.BridgeErrorCode.BUSY,
        protocol.BridgeErrorCode.BAD_REQUEST,
        protocol.BridgeErrorCode.CHANGED,
        protocol.BridgeErrorCode.OFFLINE,
        protocol.BridgeErrorCode.UNSUPPORTED,
    }
)


class PlanAttachment(Model):
    sha256: str
    filename: str


_BATCH_ITEM_CODES = {
    code.value: CODE_MAP[code]
    for code in (
        BridgeErrorCode.NOT_FOUND,
        BridgeErrorCode.AMBIGUOUS,
        BridgeErrorCode.CHANGED,
        BridgeErrorCode.ACCOUNT_MISMATCH,
        BridgeErrorCode.OFFLINE,
        BridgeErrorCode.UNSUPPORTED,
        BridgeErrorCode.BAD_REQUEST,
    )
}


class ComposePlan(Model):
    to: tuple[str, ...]
    cc: tuple[str, ...]
    bcc: tuple[str, ...]
    subject: str
    body: str
    high_importance: bool
    token: str
    sent_folder_id: str
    draft_folder_id: str
    reply_to: MessageRef | None
    display_only: bool
    attachments: tuple[PlanAttachment, ...]
    fingerprint: Fingerprint
    since_ms: int
    inbox_folder_id: str | None
    draft: MessageRef | None = None
    expected_raw_sha256: str | None = None
    sent_copy: Literal["client", "server"] = "client"

    def dispatch(
        self,
        mail: MailReads,
        binding: ThunderbirdBinding,
        prepared: Prepared,
        payloads: Mapping[str, bytes],
    ) -> DispatchResult:
        checked = self._check_payloads(mail, payloads)
        if isinstance(checked, DispatchResult):
            return checked
        specs, files = checked
        args = protocol.ComposeArgs.model_validate(
            {
                **binding.account,
                **self.model_dump(
                    exclude={"attachments", "fingerprint", "since_ms", "inbox_folder_id"}
                ),
                "mode": prepared.intent_kind.value.removeprefix("mail."),
                "attachments": tuple(specs),
            }
        )
        result = mail.client.request(Command.COMPOSE, args, protocol.ComposeResult, payloads=files)
        locator = raw = None
        if prepared.intent_kind is _K.MAIL_SEND:
            detail = "submitted to Thunderbird"
        else:
            header = result.header
            if header is None:
                return DispatchResult(
                    outcome=DispatchOutcome.UNKNOWN, detail="missing saved draft header"
                )
            # An empty Message-ID cannot name one physical draft.
            if header.internet_message_id:
                locator = encode_locator(
                    binding.account_id, header.folder_id, header.internet_message_id
                )
            raw = result.raw_sha256
            detail = "the replaced draft is still present" if result.old_copies_remaining else ""
        return DispatchResult(
            outcome=DispatchOutcome.APPLIED,
            receipt=ProviderReceipt(
                locator=locator,
                remote_sha256=raw,
                verification=Verification(client_verified=True),
                warnings=(DIALOG_ANSWERED,) if result.dialogs else (),
            ),
            detail=detail + _dialog_note(result.dialogs),
        )

    def reconcile(
        self, mail: MailReads, binding: ThunderbirdBinding, prepared: Prepared
    ) -> ReconcileResult:
        kind = prepared.intent_kind
        sending = kind is _K.MAIL_SEND
        folders: dict[str, str | None] = {"drafts": self.draft_folder_id}
        if sending:
            folders["sent"] = self.sent_folder_id
            if self.inbox_folder_id:
                folders["inbox"] = self.inbox_folder_id
            folders["outbox"] = None
        scopes = [
            protocol.CopyScope(
                folder_id=folder,
                subject=self.subject,
                since_ms=self.since_ms,
                inspect_draft=place == "drafts",
                include_attachment_hashes=True,
            )
            for place, folder in folders.items()
        ]
        if self.draft is not None:
            scopes.append(
                protocol.CopyScope(
                    folder_id=self.draft.folder_id,
                    ids=(self.draft.internet_message_id,),
                    inspect_draft=True,
                )
            )
        result = mail.copies(binding, scopes, refresh=True)
        observed = dict(zip(folders, result.scopes[: len(folders)], strict=True))
        for place in ("sent", "inbox", "drafts", "outbox") if sending else ("drafts",):
            scope = observed.get(place)
            if scope is None:
                continue
            server = self.sent_copy == "server" and place == "sent"
            found = [
                copy for copy in scope.copies if _matches(copy, self.fingerprint, place, server)
            ]
            if not found:
                continue
            if sending and place in ("drafts", "outbox"):
                return ReconcileResult(
                    status=ReconcileStatus.QUEUED, detail="waiting in Outbox or Drafts"
                )
            if len(found) > 1:
                return _unknown("several matching copies")
            return self._present(
                binding, found[0].header, found[0].raw_sha256, result.refresh_verified
            )
        if not all(scope.complete for scope in result.scopes):
            return _scan_unknown()
        if self.draft is not None:
            old = result.scopes[-1].copies
            if len(old) != 1 or old[0].raw_sha256 != self.expected_raw_sha256:
                return _unknown("the old draft changed")
        return ReconcileResult(
            status=ReconcileStatus.ABSENT,
            proof=result.refresh_verified and mail.absence_provable(prepared.source, kind),
        )

    def _check_payloads(
        self, mail: MailReads, payloads: Mapping[str, bytes]
    ) -> tuple[list[AttachmentSpec], dict[str, bytes]] | DispatchResult:
        """W-3: hashes are checked here, before any byte leaves; a mismatch is `not_applied`."""
        specs: list[AttachmentSpec] = []
        files: dict[str, bytes] = {}
        for index, item in enumerate(self.attachments, start=1):
            data = payloads.get(item.sha256)
            if data is None or sha256_bytes(data) != item.sha256:
                return DispatchResult(
                    outcome=DispatchOutcome.NOT_APPLIED,
                    detail="artifact.hash_mismatch: an attachment does not match its hash",
                )
            if len(data) > mail.limits.max_attachment_bytes:
                return DispatchResult(
                    outcome=DispatchOutcome.NOT_APPLIED, detail="request.too_large: attachment"
                )
            key = f"a{index}"
            chunks = -(-len(data) // CHUNK_BYTES)
            specs.append(
                AttachmentSpec(
                    key=key,
                    name=item.filename,
                    size=len(data),
                    sha256=item.sha256,
                    chunks=chunks,
                )
            )
            files[key] = data
        return specs, files

    def _present(
        self, binding: ThunderbirdBinding, header: Header, raw: str | None, refreshed: bool
    ) -> ReconcileResult:
        receipt = ProviderReceipt(
            locator=encode_locator(
                binding.account_id, header.folder_id, header.internet_message_id
            ),
            remote_sha256=raw,
            verification=Verification(client_verified=True, server_verified=refreshed),
        )
        return ReconcileResult(status=ReconcileStatus.PRESENT, receipt=receipt)

    def check_duplicates(self, mail: MailReads, binding: ThunderbirdBinding) -> None:
        """W-27: block a related send on loose content or incomplete coverage."""
        since = milliseconds(mail.clock.now()) - mail.limits.duplicate_lookback_days * 86_400_000
        scopes = [
            protocol.CopyScope(folder_id=folder, subject=self.subject, since_ms=since)
            for folder in (self.sent_folder_id, self.draft_folder_id, None)
        ]
        facts = mail.copies(binding, scopes)
        wanted = set(self.fingerprint.to + self.fingerprint.cc + self.fingerprint.bcc)
        empty = not normalise_body(self.body)
        for scope in facts.scopes:
            if not scope.complete or any(
                copy.body_sha256 is None
                or copy.body_sha256 == self.fingerprint.body_sha256
                or (
                    empty
                    and wanted.intersection(a.lower() for a in (*copy.to, *copy.cc, *copy.bcc))
                )
                for copy in scope.copies
            ):
                raise ChamberlainError(
                    ErrorCode.REMOTE_CHANGED,
                    "A related message may already be in Sent, Drafts or Outbox.",
                    fix="Check Sent and Drafts. If it is your own draft of this text, discard it "
                    "(mail.draft_discard) and then send. Otherwise send again only if the owner "
                    "allows a duplicate.",
                )


class MoveBaseline(Model):
    source: int
    destination: int
    read: bool | None

    def eligible(self, *, trash: bool) -> bool:
        return self.source == 1 and (trash or self.destination == 0)


class ChangePlan(Model):
    items: tuple[protocol.ChangeGroup, ...]
    before: dict[str, MoveBaseline] = Field(default_factory=dict)
    move_to: str | None = None
    trash: bool = False
    source_keeps: bool = False
    set_read: bool | None = None
    date_window: tuple[int, int] | None = None

    def dispatch(
        self,
        mail: MailReads,
        binding: ThunderbirdBinding,
        prepared: Prepared,
        payloads: Mapping[str, bytes],
    ) -> DispatchResult:
        args = protocol.ChangeArgs(
            **binding.account,
            items=self.items,
            move_to=self.move_to,
            trash=self.trash,
            source_keeps=self.source_keeps,
            set_read=self.set_read,
        )
        result = mail.client.request(Command.CHANGE, args, protocol.ChangeResult)
        expected = {(group.folder_id, mid) for group in self.items for mid in group.ids}
        seen = {(item.ref.folder_id, bare(item.ref.internet_message_id)) for item in result.items}
        if seen != expected or len(seen) != len(result.items):
            return DispatchResult(
                outcome=DispatchOutcome.UNKNOWN,
                detail="the batch reply omitted or repeated a message",
            )
        if not any(item.ok for item in result.items) and all(
            item.code in _PRE_MUTATION_ITEM_CODES for item in result.items
        ):
            return DispatchResult(outcome=DispatchOutcome.NOT_APPLIED, detail="no message changed")
        if not result.verified:
            return DispatchResult(
                outcome=DispatchOutcome.UNKNOWN, detail="the requested change was not verified"
            )
        warnings = _change_warnings(result.merged_existing_copy, result.read_state_preserved)
        return DispatchResult(
            outcome=DispatchOutcome.APPLIED,
            receipt=ProviderReceipt(
                verification=Verification(client_verified=True),
                warnings=warnings,
                read_state_preserved=result.read_state_preserved,
                items=tuple(
                    _item(
                        binding,
                        item.ref.folder_id,
                        item.ref.internet_message_id,
                        self.move_to,
                        item.ok,
                        item.code,
                    )
                    for item in result.items
                ),
            ),
            detail=", ".join(warnings),
        )

    def reconcile(
        self, mail: MailReads, binding: ThunderbirdBinding, prepared: Prepared
    ) -> ReconcileResult:
        result = self.facts(mail, binding, refresh=True)
        if not all(scope.complete for scope in result.scopes):
            return _scan_unknown()
        destination = by_id(result.scopes[-1]) if self.move_to else {}
        proof = result.refresh_verified and mail.absence_provable(
            prepared.source, prepared.intent_kind
        )
        items: list[ItemResult] = []
        pending = False
        merged = False
        preserved = True
        for group, scope in zip(self.items, result.scopes[: len(self.items)], strict=True):
            source = by_id(scope)
            for mid in group.ids:
                here, there = source.get(mid, []), destination.get(mid, [])
                if self.move_to is None:
                    if len(here) != 1:
                        return _unknown("a message is missing or doubled")
                    done = here[0].read == self.set_read
                    pending |= not done
                else:
                    before = self.before.get(mid)
                    if before is None:
                        return _unknown("move baseline is missing")
                    eligible = before.eligible(trash=self.trash)
                    unchanged = len(here) == before.source and len(there) == before.destination
                    did_merge = (
                        self.trash and before.destination > 0 and len(there) == before.destination
                    )
                    done = (
                        eligible
                        and (not here or self.source_keeps)
                        and (len(there) == before.destination + 1 or did_merge)
                    )
                    if not done and not unchanged:
                        return _unknown("the change in copy counts does not prove the move")
                    pending |= eligible and unchanged
                    merged |= done and did_merge
                    if done and self.set_read and any(not h.read for h in there):
                        return _unknown("filed flags differ")
                    if done and not self.set_read:
                        preserved &= before.read is not None and all(
                            copy.read == before.read for copy in there
                        )
                items.append(
                    _item(
                        binding,
                        group.folder_id,
                        mid,
                        self.move_to,
                        done,
                        "ambiguous" if here else "not_found",
                    )
                )
        if not any(item.ok for item in items):
            return ReconcileResult(status=ReconcileStatus.ABSENT, proof=proof)
        if pending:
            return _unknown("only some messages changed")
        return ReconcileResult(
            status=ReconcileStatus.PRESENT,
            receipt=ProviderReceipt(
                verification=Verification(
                    client_verified=True, server_verified=result.refresh_verified
                ),
                warnings=_change_warnings(merged, preserved),
                read_state_preserved=preserved if self.move_to else None,
                items=tuple(items),
            ),
        )

    def facts(
        self, mail: MailReads, binding: ThunderbirdBinding, *, refresh: bool
    ) -> protocol.CopiesResult:
        since, until = self.date_window if refresh and self.date_window else (None, None)
        scopes = [
            protocol.CopyScope(
                folder_id=group.folder_id, ids=group.ids, since_ms=since, until_ms=until
            )
            for group in self.items
        ]
        if self.move_to is not None:
            scopes.append(
                protocol.CopyScope(
                    folder_id=self.move_to, ids=self.items[0].ids, since_ms=since, until_ms=until
                )
            )
        return mail.copies(binding, scopes, refresh=refresh)


class DiscardPlan(Model):
    draft: MessageRef
    expected_raw_sha256: str

    def dispatch(
        self,
        mail: MailReads,
        binding: ThunderbirdBinding,
        prepared: Prepared,
        payloads: Mapping[str, bytes],
    ) -> DispatchResult:
        args = protocol.DraftDiscardArgs(
            **binding.account, draft=self.draft, expected_raw_sha256=self.expected_raw_sha256
        )
        result = mail.client.request(Command.DRAFT_DISCARD, args, protocol.DiscardResult)
        return DispatchResult(
            outcome=DispatchOutcome.APPLIED,
            receipt=ProviderReceipt(verification=Verification(client_verified=True)),
            detail=f"closed {result.closed} composer(s); saved mail untouched",
        )

    def reconcile(
        self, mail: MailReads, binding: ThunderbirdBinding, prepared: Prepared
    ) -> ReconcileResult:
        scope = mail.copies_of(
            binding, self.draft.folder_id, self.draft.internet_message_id, draft=True
        )
        if not scope.complete or len(scope.copies) != 1:
            return _unknown("draft not uniquely identified")
        copy = scope.copies[0]
        if copy.raw_sha256 != self.expected_raw_sha256 or copy.composers_open is None:
            return _unknown("could not verify the draft")
        if copy.composers_open == 0:
            return ReconcileResult(
                status=ReconcileStatus.PRESENT,
                receipt=ProviderReceipt(verification=Verification(client_verified=True)),
            )
        return ReconcileResult(
            status=ReconcileStatus.ABSENT,
            proof=mail.absence_provable(prepared.source, prepared.intent_kind),
        )


def _unknown(detail: str) -> ReconcileResult:
    return ReconcileResult(status=ReconcileStatus.UNKNOWN, detail=detail)


def _scan_unknown() -> ReconcileResult:
    return _unknown("a folder scan was incomplete")


def _change_warnings(merged: bool, preserved: bool | None) -> tuple[str, ...]:
    return tuple(
        code
        for condition, code in (
            (merged, "merged_existing_copy"),
            (preserved is False, "read_state_not_preserved"),
        )
        if condition
    )


def _item(
    binding: ThunderbirdBinding, folder: str, mid: str, dest: str | None, ok: bool, code: str
) -> ItemResult:
    return ItemResult(
        locator=encode_locator(binding.account_id, folder, mid),
        ok=ok,
        moved_to=encode_locator(binding.account_id, dest, mid) if ok and dest else None,
        code=None if ok else _BATCH_ITEM_CODES.get(code, ErrorCode.REMOTE_CHANGED),
    )


def by_id(scope: protocol.CopyScopeResult) -> dict[str, list[Header]]:
    by_id: dict[str, list[Header]] = {}
    for copy in scope.copies:
        by_id.setdefault(bare(copy.header.internet_message_id), []).append(copy.header)
    return by_id


def comparable(addresses: Iterable[str]) -> tuple[str, ...]:
    """Recipients as a fingerprint holds them: any order and letter case count as the same."""
    return tuple(sorted(address.lower() for address in addresses))


def _matches(
    copy: protocol.CopyFact, want: Fingerprint, place: str, server_copy: bool = False
) -> bool:
    """The copy is this write's. The server's own Sent copy may re-encode the body, so it is
    recognised by sender, subject, recipients and the write token instead of the body hash."""

    same_message = (
        parse_address(copy.header.author).address.lower() == want.sender.lower()
        and normalise_subject(copy.subject or "") == normalise_subject(want.subject)
        and comparable(copy.to) == want.to
        and comparable(copy.cc) == want.cc
    )
    if server_copy and want.token and copy.token == want.token:
        return same_message
    return (
        same_message
        and copy.body_sha256 == want.body_sha256
        and (place == "inbox" or comparable(copy.bcc) == want.bcc)
        and tuple(sorted(copy.attachment_sha256)) == want.attachment_sha256
        and copy.high_importance == want.high_importance
        and (not want.in_reply_to or want.in_reply_to in copy.in_reply_to)
    )


def _dialog_note(dialogs: tuple[str, ...]) -> str:
    if not dialogs:
        return ""
    return "; Thunderbird asked, and the add-on answered at once: " + " | ".join(
        d[:200] for d in dialogs
    )
