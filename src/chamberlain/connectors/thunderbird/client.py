"""The local bridge client: one authenticated connection per request.

The client
opens a connection through an injectable `Connector`, does the handshake,
sends one request (and its attachment chunks), reads the response and its
chunks, and reports failures as `BridgeFailure`, which says whether the
request may have reached the add-on. Nothing here retries.
"""

import base64
import json
import secrets
import socket
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Protocol, cast

from pydantic import JsonValue

from chamberlain.connectors.thunderbird import frames, protocol
from chamberlain.connectors.thunderbird.native_host import Deadlines, SocketConnection
from chamberlain.connectors.thunderbird.protocol import (
    PROTOCOL_VERSION,
    BridgeErrorCode,
    ChunkFrame,
    ClientHello,
    Command,
    Refusal,
    RequestFrame,
    ResponseFrame,
    Welcome,
)
from chamberlain.dataroot import BRIDGE_RUNTIME_FILE
from chamberlain.domain.canonical import sha256_bytes
from chamberlain.schema.base import Model
from chamberlain.schema.errors import ChamberlainError, ErrorCode

UPDATE_FIX: Final = (
    "Install the current Chamberlain add-on in Thunderbird, restart Thunderbird, "
    "and keep it running."
)

_CACHE_COMMANDS: Final = frozenset(
    {
        Command.STATUS,
        Command.FOLDERS,
        Command.QUERY,
        Command.READ,
        Command.ATTACHMENT,
        Command.CONTACTS,
        Command.CONTACT_READ,
        Command.COPIES,
        Command.CALENDAR_LIST,
        Command.CALENDAR_QUERY,
        Command.CALENDAR_READ,
    }
)

_ERRORS: Final[dict[BridgeErrorCode, tuple[ErrorCode, str]]] = {
    # The text is harness-written; the add-on's own message goes to `detail` (E-8, E-15).
    BridgeErrorCode.BAD_REQUEST: (
        ErrorCode.REQUEST_INVALID,
        "Thunderbird refused the request as malformed.",
    ),
    BridgeErrorCode.UNKNOWN_COMMAND: (
        ErrorCode.CAPABILITY_UNSUPPORTED,
        "The Thunderbird add-on has no such command.",
    ),
    BridgeErrorCode.ACCOUNT_MISMATCH: (
        ErrorCode.SOURCE_NOT_CONFIGURED,
        "The Thunderbird account is not the one configured.",
    ),
    BridgeErrorCode.NOT_FOUND: (
        ErrorCode.REQUEST_UNKNOWN_HANDLE,
        "That message or folder is not in Thunderbird.",
    ),
    BridgeErrorCode.AMBIGUOUS: (
        ErrorCode.REMOTE_AMBIGUOUS,
        "More than one message matches where one is required.",
    ),
    BridgeErrorCode.CHANGED: (
        ErrorCode.REMOTE_CHANGED,
        "The message or draft changed since it was read.",
    ),
    BridgeErrorCode.BUSY: (ErrorCode.SOURCE_BUSY, "Thunderbird is busy with another change."),
    BridgeErrorCode.TIMEOUT: (ErrorCode.SOURCE_UNAVAILABLE, "Thunderbird did not finish in time."),
    BridgeErrorCode.OFFLINE: (ErrorCode.SOURCE_UNAVAILABLE, "Thunderbird is offline."),
    BridgeErrorCode.NOT_VERIFIED: (
        ErrorCode.SOURCE_UNAVAILABLE,
        "Thunderbird could not confirm the change.",
    ),
    BridgeErrorCode.TOO_LARGE: (
        ErrorCode.REQUEST_TOO_LARGE,
        "That is too large for the Thunderbird bridge.",
    ),
    BridgeErrorCode.HASH_MISMATCH: (
        ErrorCode.ARTIFACT_HASH_MISMATCH,
        "Attachment bytes did not match their hash.",
    ),
    BridgeErrorCode.UNSUPPORTED: (
        ErrorCode.CAPABILITY_UNSUPPORTED,
        "Thunderbird does not support that.",
    ),
    BridgeErrorCode.INTERNAL: (ErrorCode.SOURCE_UNAVAILABLE, "The Thunderbird add-on failed."),
}
CODE_MAP: Final[dict[BridgeErrorCode, ErrorCode]] = {
    code: mapped for code, (mapped, _) in _ERRORS.items()
}


class BridgeFailure(ChamberlainError):
    """A bridge failure; `sent` is True when the request may have reached the add-on."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        sent: bool,
        mutation: str = "none",
        bridge_code: BridgeErrorCode | None = None,
        fix: str | None = None,
        detail: str = "",
    ) -> None:
        super().__init__(code, message, fix=fix, detail=detail)
        self.sent = sent
        self.mutation = mutation
        self.bridge_code = bridge_code

    @property
    def proven_not_applied(self) -> bool:
        """The connector may call a write `not_applied` only on this (P-10)."""
        return not self.sent or (self.bridge_code is not None and self.mutation == "none")


def _down(
    message: str,
    *,
    sent: bool = False,
    mutation: str = "none",
    fix: str | None = None,
    detail: str = "",
) -> BridgeFailure:
    return BridgeFailure(
        ErrorCode.SOURCE_UNAVAILABLE, message, sent=sent, mutation=mutation, fix=fix, detail=detail
    )


def _unreadable_state() -> BridgeFailure:
    return _down("The bridge state is unreadable.")


def _unexpected_answer(fix: str | None = None) -> BridgeFailure:
    return _down("The bridge answered unexpectedly.", fix=fix)


def _refused(answer: Refusal, detail: str = "") -> BridgeFailure:
    message = f"The Thunderbird bridge refused: {answer.code.value}."
    return _down(message, fix=UPDATE_FIX, detail=detail)


class Connector(Protocol):
    def open(self, timeout: float) -> SocketConnection: ...

    def token(self) -> str: ...


class RuntimeConnector:
    """Find the host through `runtime.json` in the bridge directory and connect to loopback."""

    def __init__(self, bridge_dir: Path) -> None:
        self._runtime = bridge_dir / BRIDGE_RUNTIME_FILE

    def _state(self) -> dict[str, JsonValue]:
        try:
            state: object = json.loads(self._runtime.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise _down(
                "The Thunderbird bridge is not running.",
                fix="Start Thunderbird with the Chamberlain add-on installed.",
            ) from None
        if not isinstance(state, dict):
            raise _unreadable_state()
        return cast(dict[str, JsonValue], state)

    def token(self) -> str:
        return str(self._state().get("token", ""))

    def open(self, timeout: float) -> SocketConnection:
        state = self._state()
        port = state.get("port")
        if not isinstance(port, int):
            raise _unreadable_state()
        try:
            connection = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        except OSError as error:
            raise _down(
                "The Thunderbird bridge did not answer.",
                fix="Start Thunderbird and keep it running.",
                detail=str(error),
            ) from None
        return SocketConnection(connection)


@dataclass
class Reply:
    result: Model
    chunks: dict[str, list[ChunkFrame]] = field(default_factory=lambda: {})

    def assembled(self, name: str, *, expected: int) -> bytes:
        """The bytes of one chunked transfer, every chunk hash verified (P-8)."""
        parts = self.chunks.get(name, [])
        if len(parts) != expected:
            raise hash_mismatch("chunk count")
        out = bytearray()
        for index, chunk in enumerate(parts):
            try:
                raw = base64.b64decode(chunk.data, validate=True)
            except ValueError:
                raise hash_mismatch("chunk encoding") from None
            if (
                chunk.index != index
                or sha256_bytes(raw) != chunk.sha256
                or len(raw) > frames.CHUNK_BYTES
            ):
                raise hash_mismatch("chunk hash")
            out.extend(raw)
        return bytes(out)


def hash_mismatch(what: str = "") -> ChamberlainError:
    return ChamberlainError(
        ErrorCode.ARTIFACT_HASH_MISMATCH,
        "The attachment bytes did not match their hash.",
        detail=what,
    )


def split_chunks(data: bytes) -> list[bytes]:
    if not data:
        return []
    size = frames.CHUNK_BYTES
    return [data[start : start + size] for start in range(0, len(data), size)]


class BridgeClient:
    def __init__(
        self,
        connector: Connector,
        deadlines: Deadlines | None = None,
        *,
        cache_only: bool = False,
        monotonic: Callable[[], float] = time.monotonic,
        new_id: Callable[[], str] = lambda: secrets.token_hex(16),
    ) -> None:
        self._connector = connector
        self.deadlines = deadlines or Deadlines()
        self._cache_only = cache_only
        self._monotonic = monotonic
        self._new_id = new_id

    # --- handshake ----------------------------------------------------------------

    def hello(self) -> Welcome:
        """Connect, handshake without extra requirements, and say what the add-on offers."""
        connection = self._connector.open(timeout=5)
        try:
            return self._handshake(connection)
        finally:
            connection.close()

    def _handshake(self, connection: SocketConnection) -> Welcome:
        try:
            hello = ClientHello(
                v=PROTOCOL_VERSION, id=self._new_id(), token=self._connector.token()
            )
            connection.settimeout(10)
            frames.write_frame(connection, protocol.dump_frame(hello), frames.LOCAL_LIMIT)
            raw = frames.read_frame(connection, frames.LOCAL_LIMIT)
        except BridgeFailure:
            raise
        except ChamberlainError as error:
            raise _down("The Thunderbird bridge handshake failed.", detail=error.detail) from None
        if raw is None:
            raise _down("The bridge closed the connection.")
        try:
            answer = protocol.parse_frame(raw)
        except ChamberlainError:
            raise _unexpected_answer(fix=UPDATE_FIX) from None
        if isinstance(answer, Refusal):
            raise _refused(answer, answer.message)
        if not isinstance(answer, Welcome):
            raise _unexpected_answer()
        if answer.v != PROTOCOL_VERSION:
            raise _down(
                "The Thunderbird add-on is out of date.",
                fix=UPDATE_FIX,
                detail=f"version {answer.v}",
            )
        return answer

    # --- one request --------------------------------------------------------------

    def request[M: Model](
        self,
        cmd: Command,
        args: Model,
        result_type: type[M],
        *,
        payloads: Mapping[str, bytes] | None = None,
        calendar: bool = False,
    ) -> M:
        """Send one request and return its result as `result_type`."""
        return typed(self.call(cmd, args, payloads=payloads, calendar=calendar), result_type)

    def call(
        self,
        cmd: Command,
        args: Model,
        *,
        payloads: Mapping[str, bytes] | None = None,
        calendar: bool = False,
    ) -> Reply:
        """Send one request. `payloads` maps each attachment key to its bytes.

        Calendar commands require the add-on's calendar helper to be available.
        """
        if self._cache_only and (
            cmd not in _CACHE_COMMANDS
            or (cmd is Command.COPIES and getattr(args, "refresh", False))
        ):
            raise BridgeFailure(
                ErrorCode.CAPABILITY_UNSUPPORTED,
                "A read-only snapshot can only read the Thunderbird cache.",
                sent=False,
            )
        is_write = cmd in protocol.WRITE_COMMANDS
        limit = self.deadlines.client_write if is_write else self.deadlines.client_read
        connection = self._connector.open(timeout=5)
        try:
            welcome = self._handshake(connection)
            if calendar and not welcome.calendar_available:
                raise _down("The Thunderbird calendar helper is unavailable.")
            started = self._monotonic()
            request_id = self._new_id()
            request = RequestFrame(
                v=PROTOCOL_VERSION,
                id=request_id,
                cmd=cmd.value,
                args=args.model_dump(mode="json"),
            )
            body = protocol.dump_frame(request)
            outgoing = [body]
            for key, data in (payloads or {}).items():
                for index, piece in enumerate(split_chunks(data)):
                    chunk = ChunkFrame(
                        v=PROTOCOL_VERSION,
                        id=request_id,
                        name=key,
                        index=index,
                        data=base64.b64encode(piece).decode("ascii"),
                        sha256=sha256_bytes(piece),
                    )
                    outgoing.append(protocol.dump_frame(chunk))
            for item in outgoing:  # nothing leaves before every frame fits its limit
                frames.encode_frame(item, frames.TO_ADDON_LIMIT)
            return self._exchange(connection, cmd, request_id, outgoing, started, limit)
        finally:
            connection.close()

    def _exchange(
        self,
        connection: SocketConnection,
        cmd: Command,
        request_id: str,
        outgoing: list[bytes],
        started: float,
        limit: float,
    ) -> Reply:
        write = cmd in protocol.WRITE_COMMANDS
        mutation = "possible" if write else "none"

        def lost(message: str, detail: str = "") -> BridgeFailure:
            return _down(message, sent=True, mutation=mutation, detail=detail)

        try:
            connection.settimeout(limit)
            for item in outgoing:
                frames.write_frame(connection, item, frames.LOCAL_LIMIT)
        except ChamberlainError as error:
            raise lost("The request could not be delivered.", error.detail) from None
        chunks: dict[str, list[ChunkFrame]] = {}
        while True:
            remaining = limit - (self._monotonic() - started)
            if remaining <= 0:
                raise lost("The Thunderbird bridge did not answer in time.")
            try:
                connection.settimeout(remaining)
                raw = frames.read_frame(connection, frames.LOCAL_LIMIT)
            except ChamberlainError as error:
                raise lost(frames.CONNECTION_FAILED, error.detail) from None
            if raw is None:
                raise lost("The Thunderbird bridge closed the connection.")
            try:
                frame = protocol.parse_frame(raw)
            except ChamberlainError as error:
                raise lost(
                    "The Thunderbird bridge answered in an unknown form.", error.detail
                ) from None
            if isinstance(frame, ChunkFrame) and frame.id == request_id:
                chunks.setdefault(frame.name, []).append(frame)
                continue
            if isinstance(frame, Refusal):
                raise _refused(frame)
            if isinstance(frame, ResponseFrame) and frame.id == request_id:
                return self._finish(frame, cmd, chunks, mutation)
            raise lost("The Thunderbird bridge sent an unexpected message.")

    def _finish(
        self,
        frame: ResponseFrame,
        cmd: Command,
        chunks: dict[str, list[ChunkFrame]],
        mutation: str,
    ) -> Reply:
        if not frame.ok:
            error = frame.error
            if error is None:
                raise _down("Malformed error.", sent=True, mutation=mutation)
            raise BridgeFailure(
                *_ERRORS[error.code],
                sent=True,
                mutation=error.mutation,
                bridge_code=error.code,
                detail=error.message,
            )
        try:
            result = protocol.parse_result(cmd, frame.result or {})
        except ChamberlainError as error:
            raise _down(
                error.message, sent=True, mutation=mutation, fix=UPDATE_FIX, detail=error.detail
            ) from None
        if sum(len(v) for v in chunks.values()) != frame.chunks:
            raise _down(
                "The Thunderbird bridge lost part of a transfer.", sent=True, mutation=mutation
            )
        return Reply(result=result, chunks=chunks)


def typed[M: Model](reply: Reply, model: type[M]) -> M:
    if not isinstance(reply.result, model):
        raise ChamberlainError(ErrorCode.INTERNAL_UNEXPECTED, "Unexpected bridge result type.")
    return reply.result
