"""Mail reads in a rehearsal: provider cache plus confirmed local mutations."""

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass

from chamberlain.domain.canonical import sha256_bytes, sha256_text
from chamberlain.domain.capabilities import CapabilitySet, SourceHealth
from chamberlain.domain.intents import (
    AttachmentRef,
    MailDraftDiscard,
    MailDraftSave,
    MailDraftUpdate,
    MailIntent,
    MailMarkRead,
    MailMove,
    MailSend,
    MailTrash,
)
from chamberlain.domain.mail import (
    Address,
    AttachmentBytes,
    AttachmentMeta,
    Folder,
    FolderRole,
    MailQuery,
    Message,
    MessageSummary,
    folded_message_id,
)
from chamberlain.domain.operations import DispatchResult, Prepared, ReconcileResult
from chamberlain.memory.artifacts import ArtifactService
from chamberlain.ports.mail import MailPort
from chamberlain.ports.page import Page
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.writes.delivery_check import own_address
from chamberlain.writes.rehearsal_projection import (
    Change,
    history,
    merged_page,
    missing,
    no_provider_write,
)


def _locators(change: Change) -> tuple[str, ...]:
    match change.intent:
        case MailSend() | MailDraftSave():
            return (change.receipt.locator or change.synthetic_locator,)
        case MailDraftUpdate(draft=draft) | MailDraftDiscard(draft=draft):
            return (change.refs[draft],)
        case MailMove() | MailTrash() | MailMarkRead():
            return tuple(item.locator for item in change.receipt.items if item.ok)
        case _:
            return ()


@dataclass(frozen=True)
class _Mail:
    message: Message
    attachments: tuple[AttachmentRef, ...] | None = None


@dataclass(frozen=True)
class RehearsalMail:
    real: MailPort
    db: sqlite3.Connection
    artifacts: ArtifactService

    def capabilities(self, source: str) -> CapabilitySet:
        return self.real.capabilities(source)

    def health(self, source: str) -> SourceHealth:
        return self.real.health(source)

    def folders(self, source: str) -> list[Folder]:
        return self.real.folders(source)

    def _changes(self, source: str) -> dict[str, list[Change]]:
        projected: dict[str, list[Change]] = {}
        for change in history(self.db, source):
            for locator in _locators(change):
                projected.setdefault(locator, []).append(change)
        return projected

    def _folder(self, source: str, role: FolderRole) -> str:
        folder = next((item.id for item in self.folders(source) if item.role is role), None)
        if folder is None:
            raise ChamberlainError(
                ErrorCode.SOURCE_NOT_CONFIGURED, f"No {role.value} folder is bound."
            )
        return folder

    def _composed(
        self, locator: str, change: Change, intent: MailSend | MailDraftSave | MailDraftUpdate
    ) -> _Mail | None:
        if isinstance(intent, MailSend):
            folder = next(
                (item.id for item in self.folders(intent.source) if item.role is FolderRole.SENT),
                None,
            )
            if folder is None:
                return None
        else:
            folder = self._folder(intent.source, FolderRole.DRAFTS)
        metadata: list[AttachmentMeta] = []
        for index, attachment in enumerate(intent.attachments):
            artifact = self.artifacts.info(attachment.artifact)
            metadata.append(
                AttachmentMeta(
                    id=str(index),
                    filename=attachment.filename,
                    size=artifact.size,
                    media_type=artifact.media_type,
                )
            )
        message = Message(
            source=intent.source,
            locator=locator,
            folder_id=folder,
            internet_message_id=intent.message_id or "",
            subject=intent.subject,
            sender=Address(
                address=own_address(self.db, intent.source) or "owner@rehearsal.invalid"
            ),
            to=tuple(Address(address=address) for address in intent.to),
            cc=tuple(Address(address=address) for address in intent.cc),
            date=change.at,
            unread=False,
            preview=intent.body[:160],
            body_text=intent.body,
            raw_sha256=sha256_text(change.operation + ":" + intent.model_dump_json()),
            has_attachments=bool(metadata),
            attachments=tuple(metadata),
        )
        return _Mail(message, intent.attachments)

    def _item(self, source: str, locator: str, changes: list[Change]) -> _Mail | None:
        # The latest save/update/discard supplies a complete message or a tombstone.
        # Beyond it only folder and read-state changes can modify the result.
        start = 0
        item: _Mail | None = None
        for index in range(len(changes) - 1, -1, -1):
            change = changes[index]
            if isinstance(change.intent, MailDraftDiscard):
                return None
            if isinstance(change.intent, MailSend | MailDraftSave | MailDraftUpdate):
                item = self._composed(locator, change, change.intent)
                if item is None:  # This source has no Sent folder to project a copy into.
                    return None
                start = index + 1
                break
        if item is None:
            item = _Mail(self.real.read(source, locator))
        fields: dict[str, str | bool] = {}
        for change in changes[start:]:
            match change.intent:
                case MailMove(to_folder=folder, mark_read=mark):
                    fields["folder_id"] = folder
                    if mark:
                        fields["unread"] = False
                case MailTrash():
                    fields["folder_id"] = self._folder(source, FolderRole.TRASH)
                case MailMarkRead(read=read):
                    fields["unread"] = not read
                case _:
                    pass
        return _Mail(item.message.model_copy(update=fields), item.attachments)

    def read(self, source: str, locator: str) -> Message:
        changes = self._changes(source).get(locator)
        if changes is None:
            return self.real.read(source, locator)
        item = self._item(source, locator, changes)
        if item is None:
            raise missing("message")
        return item.message

    def resolve(self, source: str, locator: str) -> MessageSummary:
        if locator not in self._changes(source):
            return self.real.resolve(source, locator)
        return self.read(source, locator)

    def folder_of(self, source: str, locator: str) -> str:
        if changes := self._changes(source).get(locator):
            for change in reversed(changes):
                match change.intent:
                    case MailMove(to_folder=folder):
                        return folder
                    case MailTrash():
                        return self._folder(source, FolderRole.TRASH)
                    case MailSend():
                        return self._folder(source, FolderRole.SENT)
                    case MailDraftSave() | MailDraftUpdate():
                        return self._folder(source, FolderRole.DRAFTS)
                    case MailDraftDiscard():
                        raise missing("message")
                    case _:
                        pass
        return self.real.folder_of(source, locator)

    def attachment(self, source: str, locator: str, attachment_id: str) -> AttachmentBytes:
        changes = self._changes(source).get(locator)
        if changes is None:
            return self.real.attachment(source, locator, attachment_id)
        item = self._item(source, locator, changes)
        if item is None:
            raise missing("message")
        if item.attachments is None:
            return self.real.attachment(source, locator, attachment_id)
        for meta, ref in zip(item.message.attachments, item.attachments, strict=True):
            if meta.id == attachment_id:
                data = self.artifacts.read_bytes(ref.artifact)
                if sha256_bytes(data) != ref.sha256:
                    raise ChamberlainError(
                        ErrorCode.ARTIFACT_HASH_MISMATCH, "The rehearsal attachment changed."
                    )
                return AttachmentBytes(meta=meta, data=data, sha256=ref.sha256)
        raise missing("attachment")

    def search(
        self, source: str, query: MailQuery, cursor: str | None = None
    ) -> Page[MessageSummary]:
        changes = self._changes(source)
        if not changes:
            return self.real.search(source, query, cursor)
        projected: list[MessageSummary] = []
        for locator, track in changes.items():
            try:
                item = self._item(source, locator, track)
            except ChamberlainError as error:
                if error.code is not ErrorCode.REQUEST_UNKNOWN_HANDLE:
                    raise
                continue
            if item is not None and _matches(item.message, query):
                projected.append(item.message)
        revision = max(entries[-1].sequence for entries in changes.values())
        return merged_page(
            Page[MessageSummary],
            source,
            query,
            cursor,
            query.limit,
            revision,
            projected,
            lambda after: self.real.search(source, query, after),
            lambda item: item.locator in changes,
            lambda item: (item.date, item.locator),
            descending=True,
        )

    def prepare(self, intent: MailIntent, refs: Mapping[str, str]) -> Prepared:
        changes = self._changes(intent.source)
        if not any(locator in changes for locator in refs.values()):
            return self.real.prepare(intent, refs)
        source = intent.source
        if isinstance(intent, MailDraftUpdate | MailDraftDiscard):
            draft = self.read(source, refs[intent.draft])
            if draft.raw_sha256 != intent.expected_sha256:
                raise ChamberlainError(
                    ErrorCode.REMOTE_CHANGED, "The draft changed since it was read."
                )
            if draft.folder_id != self._folder(source, FolderRole.DRAFTS):
                raise ChamberlainError(
                    ErrorCode.REMOTE_CHANGED, "The draft is no longer in Drafts."
                )
        if (
            isinstance(intent, MailSend | MailDraftSave | MailDraftUpdate)
            and intent.reply_to is not None
        ):
            self.read(source, refs[intent.reply_to])
        if isinstance(intent, MailMove | MailTrash):
            folders = {self.read(source, refs[handle]).folder_id for handle in intent.messages}
            if folders != {intent.from_folder}:
                raise ChamberlainError(ErrorCode.REMOTE_CHANGED, "The messages changed folders.")
            target = (
                intent.to_folder
                if isinstance(intent, MailMove)
                else self._folder(source, FolderRole.TRASH)
            )
            if target in folders:
                raise ChamberlainError(
                    ErrorCode.REMOTE_CHANGED, "The messages are already in that folder."
                )
            if not any(folder.id == target for folder in self.folders(source)):
                raise ChamberlainError(
                    ErrorCode.REQUEST_INVALID, "The destination folder does not exist."
                )
        elif isinstance(intent, MailMarkRead):
            for handle in intent.messages:
                self.read(source, refs[handle])
        return Prepared(source=source, intent_kind=intent.kind)

    def dispatch(
        self, prepared: Prepared, key: str, payloads: Mapping[str, bytes]
    ) -> DispatchResult:
        raise no_provider_write()

    def reconcile(self, prepared: Prepared, key: str) -> ReconcileResult:
        raise no_provider_write()


def _matches(message: Message, query: MailQuery) -> bool:
    return (
        (query.folder_id is None or message.folder_id == query.folder_id)
        and (
            query.internet_message_id is None
            or folded_message_id(message.internet_message_id)
            == folded_message_id(query.internet_message_id)
        )
        and (query.since is None or message.date >= query.since)
        and (query.until is None or message.date <= query.until)
        and (query.unread is None or message.unread == query.unread)
        and (
            not query.text
            or query.text.casefold()
            in f"{message.subject}\n{message.body_text}\n{message.sender.address}".casefold()
        )
    )
