"""The write state machine against the fake provider."""

import sqlite3
from contextlib import AbstractContextManager
from typing import Any

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from chamberlain.domain.canonical import sha256_bytes
from chamberlain.domain.handles import HandleKind
from chamberlain.domain.intents import (
    AttachmentRef,
    CalendarDelete,
    CalendarUpdate,
    MailMarkRead,
    MailMove,
    MailSend,
    MailTrash,
    WriteIntent,
)
from chamberlain.domain.operations import OperationState, ReconcileResult, ReconcileStatus
from chamberlain.limits import (
    ABSENCE_MARGIN_SECONDS,
    AUDIT_DAYS,
    CONNECTOR_DEADLINE_SECONDS,
    SETTLE_AFTER_MINUTES,
)
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.writes import control, repo
from chamberlain.writes.maintenance import delete_old_records, maintain
from chamberlain.writes.models import OperationRow
from chamberlain_dev.fakes import Fault
from support.stored import row_count
from support.write_rig import (
    CALENDAR,
    MAIL,
    SESSION,
    SimulatedCrash,
    WriteRig,
    make_rig,
)

S = OperationState


def fails(code: ErrorCode) -> AbstractContextManager[pytest.ExceptionInfo[ChamberlainError]]:
    """`with fails(code) as raised:` passes only for that exact error code."""
    return _Fails(code)


class _Fails(AbstractContextManager[pytest.ExceptionInfo[ChamberlainError]]):
    def __init__(self, code: ErrorCode) -> None:
        self._code = code
        self._inner = pytest.raises(ChamberlainError)
        self._info: pytest.ExceptionInfo[ChamberlainError] | None = None

    def __enter__(self) -> pytest.ExceptionInfo[ChamberlainError]:
        self._info = self._inner.__enter__()
        return self._info

    def __exit__(self, *exc: object) -> bool:
        suppressed = bool(self._inner.__exit__(*exc))  # type: ignore[arg-type]
        if suppressed:
            assert self._info is not None
            assert self._info.value.code is self._code, self._info.value.code
        return suppressed


def test_w18_a_changed_intent_cannot_reuse_the_grant(rig: WriteRig) -> None:
    """Old: test_exact_move_is_durable (second half)."""
    approved = rig.ready_send()
    rig.engine().do(approved.handle)
    changed = rig.engine().propose_intent(rig.send(body="A different note."))
    assert not changed.ready
    assert changed.operation is not None
    assert changed.operation.handle != approved.handle
    with fails(ErrorCode.GRANT_REQUIRED):
        rig.engine().do(changed.operation.handle)
    assert rig.sent_copies() == 1


def test_w10_w11_busy_before_dispatch_frees_the_grant_and_a_retry_works(rig: WriteRig) -> None:
    """Old: test_client_busy_before_dispatch_can_be_retried_with_same_grant."""
    first = rig.ready_send()
    rig.fake.arm(Fault.BUSY_BEFORE_APPLY)
    with fails(ErrorCode.SOURCE_BUSY):
        rig.engine().do(first.handle)
    failed = rig.engine().get(first.handle)
    assert failed.state is S.FAILED_CLEAN
    assert failed.grant is not None
    grant = repo.get_grant(rig.db, failed.grant)
    assert grant is not None
    assert grant.state.value == "active"
    assert repo.sends_since(rig.db, failed.source_id, "2000-01-01T00:00:00Z", "x") == 0, (
        "a send that provably did not happen does not count against the hourly cap"
    )
    with fails(ErrorCode.SOURCE_BUSY):
        rig.engine().do(first.handle)
    retry = rig.engine().propose_intent(rig.send())
    assert retry.ready
    assert retry.operation is not None
    assert retry.operation.handle != first.handle
    done = rig.engine().do(retry.operation.handle)
    assert done.state is S.CONFIRMED
    assert done.idempotency_key != failed.idempotency_key
    assert done.reconcile_token
    assert failed.reconcile_token
    assert done.reconcile_token != failed.reconcile_token
    assert rig.sent_copies() == 1
    spent = repo.get_grant(rig.db, failed.grant)
    assert spent is not None
    assert spent.state.value == "spent"


def test_w11_a_failed_prepare_releases_and_never_burns_the_grant(rig: WriteRig) -> None:
    handle = rig.seed_message()
    intent = MailMove(source=MAIL, messages=(handle,), to_folder="f-archive")
    eng = rig.engine()
    proposal = eng.propose_intent(intent)
    approved = rig.approve(proposal)
    assert approved.operation is not None
    rig.fake.world.mail[MAIL].clear()
    with fails(ErrorCode.REQUEST_UNKNOWN_HANDLE):
        eng.do(approved.operation.handle)
    op = eng.get(approved.operation.handle)
    assert op.state is S.FAILED_CLEAN
    assert rig.fake.dispatch_log == []


def _approve_and_do(rig: WriteRig, intent: WriteIntent) -> OperationRow:
    """Propose, approve as the owner would, and do it: the confirmed operation."""
    approved = rig.approve(rig.engine().propose_intent(intent))
    assert approved.operation is not None
    done = rig.engine().do(approved.operation.handle)
    assert done.state is S.CONFIRMED
    return done


def test_w4_p14_trash_goes_to_the_recoverable_folder_and_the_handle_survives(
    rig: WriteRig,
) -> None:
    """Old: test_trash_uses_only_approved_configured_recoverable_destination (R4 repoint)."""
    handle = rig.seed_message("<keep@example.org>")
    before = rig.refs.locate(handle)[1]
    _approve_and_do(rig, MailTrash(source=MAIL, messages=(handle,)))
    assert rig.fake.mail.copies(MAIL, "<keep@example.org>", "f-trash") == 1
    assert rig.fake.mail.copies(MAIL, "<keep@example.org>", "f-inbox") == 0
    assert rig.refs.locate(handle)[1] != before
    assert rig.refs.locate(handle)[1].startswith("f-trash/")


def test_w19_restored_mail_can_be_trashed_again_but_active_proposals_still_match(
    rig: WriteRig,
) -> None:
    engine = rig.engine()
    handle = rig.seed_message()
    trash = MailTrash(source=MAIL, messages=(handle,))
    first = rig.approve(engine.propose_intent(trash)).operation
    assert first is not None
    assert engine.do(first.handle).state is S.CONFIRMED

    restore = MailMove(source=MAIL, messages=(handle,), to_folder="f-inbox")
    move = rig.approve(engine.propose_intent(restore)).operation
    assert move is not None
    assert engine.do(move.handle).state is S.CONFIRMED

    second = engine.propose_intent(trash)
    assert second.operation is not None
    assert second.operation.handle != first.handle
    assert engine.propose_intent(trash).operation == second.operation
    approved = rig.approve(second).operation
    assert approved is not None
    done = engine.do(approved.handle)
    assert done.state is S.CONFIRMED
    assert engine.do(approved.handle).receipt_json == done.receipt_json
    assert len(rig.fake.dispatch_log) == 3


def test_p11_an_uncertain_move_reconciles_without_a_second_mutation(rig: WriteRig) -> None:
    """Old: test_uncertain_move_reconciles_without_a_second_mutation."""
    handle = rig.seed_message("<mv@example.org>")
    move = MailMove(source=MAIL, messages=(handle,), to_folder="f-archive")
    proposal = rig.engine().propose_intent(move)
    approved = rig.approve(proposal)
    assert approved.operation is not None
    rig.fake.arm(Fault.LOSE_RESPONSE_AFTER_APPLY)
    rig.fake.arm(Fault.STALE, 3)
    with fails(ErrorCode.OPERATION_UNCERTAIN):
        rig.engine().do(approved.operation.handle)
    key = rig.engine().get(approved.operation.handle).idempotency_key
    rig.fake.disarm(Fault.STALE)
    op, changed = rig.engine().reconcile(approved.operation.handle)
    assert changed
    assert op.state is S.CONFIRMED
    assert rig.fake.dispatch_count(key) == 1
    assert rig.fake.mail.copies(MAIL, "<mv@example.org>", "f-archive") == 1


def test_w13_the_agent_can_confirm_an_uncertain_write_with_observed_evidence(rig: WriteRig) -> None:
    op = rig.ready_send()
    rig.fake.arm(Fault.LOSE_RESPONSE_AFTER_APPLY)
    rig.mail.reconcile_script = [ReconcileResult(status=ReconcileStatus.UNKNOWN)] * 10
    with fails(ErrorCode.OPERATION_UNCERTAIN):
        rig.engine().do(op.handle)
    assert rig.sent_copies() == 1
    evidence = rig.evidence.add(text="Found the message in Sent.", owner=op.handle, session=SESSION)
    resolved, changed = rig.engine().reconcile(op.handle, happened_evidence=evidence)
    assert changed
    assert resolved.state is S.CONFIRMED
    assert rig.engine().reconcile(op.handle) == (resolved, False)
    assert rig.sent_copies() == 1


def test_w14_a_client_verified_send_is_upgraded_by_reading_back(rig: WriteRig) -> None:
    op = rig.ready_send()
    done = rig.engine().do(op.handle)
    assert not rig.pauses  # the owner's request never waits for the read-back
    assert rig.engine().upgrade_verification() == 1
    view = rig.engine().view(rig.engine().get(done.handle))
    assert view.check is None
    assert rig.engine().get(done.handle).server_verified


def test_w14_failure_to_upgrade_never_changes_the_state(rig: WriteRig) -> None:
    op = rig.ready_send()
    rig.fake.arm(Fault.STALE, 10)
    done = rig.engine().do(op.handle)
    assert done.state is S.CONFIRMED
    assert rig.engine().upgrade_verification() == 0
    assert not rig.engine().get(op.handle).server_verified


def _send_with_attachment(rig: WriteRig, data: bytes) -> tuple[str, str]:
    artifact = rig.artifacts.put(data, owner="ses_testsession01")
    rig.know("friend@example.org")
    intent = MailSend(
        source=MAIL,
        to=("friend@example.org",),
        subject="With file",
        body="See attached.",
        attachments=(
            AttachmentRef(artifact=artifact, sha256=sha256_bytes(data), filename="a.bin"),
        ),
    )
    proposal = rig.engine().propose_intent(intent)
    approved = rig.approve(proposal)
    assert approved.operation is not None
    return artifact, approved.operation.handle


def _refused_for_hash(rig: WriteRig, handle: str) -> None:
    """`do` refuses the attachment's bytes and nothing is sent."""
    with fails(ErrorCode.ARTIFACT_HASH_MISMATCH):
        rig.engine().do(handle)
    assert rig.engine().get(handle).state is S.FAILED_CLEAN
    assert rig.sent_copies() == 0
    assert rig.fake.dispatch_log == []


def test_w3_changed_attachment_bytes_are_rejected_and_nothing_is_sent(rig: WriteRig) -> None:
    """Old: test_attachment_changed_bytes_are_rejected."""
    artifact, handle = _send_with_attachment(rig, b"original bytes")
    rig.artifacts.blobs[artifact] = b"tampered bytes"
    _refused_for_hash(rig, handle)


def test_w3_bytes_changed_between_prepare_and_dispatch_are_caught_by_the_second_check(
    rig: WriteRig,
) -> None:
    artifact, handle = _send_with_attachment(rig, b"original bytes")
    rig.mail.after_prepare = lambda: rig.artifacts.blobs.update({artifact: b"tampered later"})
    _refused_for_hash(rig, handle)


def test_w3_an_attachment_is_held_by_the_operation_until_it_ends(rig: WriteRig) -> None:
    """Old: test_pending_send_survives_cleanup (M-11)."""
    artifact, handle = _send_with_attachment(rig, b"hold me")
    assert handle in rig.artifacts.owners[artifact]
    rig.engine().do(handle)
    assert handle not in rig.artifacts.owners[artifact]
    assert rig.sent_copies() == 1


def test_w3_attachments_are_artifact_handles_never_paths() -> None:
    """Old: test_attachment_paths_outside_private_data_are_rejected."""
    with pytest.raises(ValueError, match="artifact"):
        AttachmentRef(artifact="C:/secrets/key.pem", sha256="0" * 64, filename="k")


def test_w24_mark_read_reports_per_message_results_and_is_not_retried(rig: WriteRig) -> None:
    """Old: test_mark_read_needs_the_permission_default_and_reports_partial_results."""
    first = rig.seed_message("<one@example.org>")
    second = rig.seed_message("<two@example.org>")
    proposal = rig.engine().propose_intent(MailMarkRead(source=MAIL, messages=(first, second)))
    approved = rig.approve(proposal)
    assert approved.operation is not None

    def duplicate_the_second_message() -> None:
        rig.fake.mail.add_message(MAIL, internet_message_id="<two@example.org>")

    rig.mail.before_dispatch = duplicate_the_second_message
    done = rig.engine().do(approved.operation.handle)
    assert done.state is S.CONFIRMED
    view = rig.engine().view(done)
    assert (view.items_ok, view.items_failed) == (1, 1)
    assert not rig.fake.mail.is_unread(MAIL, rig.refs.locate(first)[1])
    assert len(rig.fake.dispatch_log) == 1


def test_p16_a_calendar_create_is_exact_and_a_repeat_does_not_duplicate(rig: WriteRig) -> None:
    """Old: test_calendar_write_exact_id_and_old_version."""
    done = _approve_and_do(rig, rig.event())
    uid = done.reconcile_token or ""
    assert uid
    assert rig.fake.calendar.count(CALENDAR, uid) == 1
    rig.engine().do(done.handle)
    assert rig.fake.calendar.count(CALENDAR, uid) == 1


def test_p11_a_calendar_timeout_settles_from_a_readback_without_reissuing(rig: WriteRig) -> None:
    """Old: test_calendar_timeout_settles_only_from_exact_readback_without_reissuing."""
    proposal = rig.engine().propose_intent(rig.event("Slow lunch"))
    approved = rig.approve(proposal)
    assert approved.operation is not None

    def go_slow() -> None:
        rig.fake.arm(Fault.SLOW)

    rig.calendar.before_dispatch = go_slow
    # The late write lands inside the immediate-settle window, so `do` may already see it.
    try:
        done = rig.engine().do(approved.operation.handle)
    except ChamberlainError:
        done, _ = rig.engine().reconcile(approved.operation.handle)
    assert done.state is S.CONFIRMED
    assert len(rig.fake.dispatch_log) == 1
    assert rig.fake.calendar.count(CALENDAR, done.reconcile_token or "") == 1


def test_d1_owner_calendar_writes_without_attendees_need_nobody(rig: WriteRig) -> None:
    """Create, update and delete on an event with no attendees tell no one (D1)."""
    created = rig.engine().propose_intent(rig.event())
    assert created.ready
    fields = rig.event().event
    locator = rig.fake.calendar.add_event(CALENDAR, fields)
    handle = rig.refs.remember(HandleKind.CALENDAR_EVENT, CALENDAR, locator)
    stored = rig.fake.calendar.read(CALENDAR, locator)
    update = CalendarUpdate(
        source=CALENDAR,
        event_ref=handle,
        expected_etag=stored.etag,
        event=fields.model_copy(update={"title": "Lunch moved"}),
    )
    delete = CalendarDelete(source=CALENDAR, event_ref=handle, expected_etag=stored.etag)
    assert rig.engine().propose_intent(update).ready
    assert rig.engine().propose_intent(delete).ready


def test_d1_updating_or_cancelling_an_event_with_guests_needs_the_owner_even_dropping_them(
    rig: WriteRig,
) -> None:
    fields = rig.event(attendees=("guest@example.org",)).event
    locator = rig.fake.calendar.add_event(CALENDAR, fields)
    handle = rig.refs.remember(HandleKind.CALENDAR_EVENT, CALENDAR, locator)
    stored = rig.fake.calendar.read(CALENDAR, locator)
    quiet = fields.model_copy(update={"title": "Lunch moved", "attendees": ()})
    update = CalendarUpdate(
        source=CALENDAR, event_ref=handle, expected_etag=stored.etag, event=quiet
    )
    delete = CalendarDelete(source=CALENDAR, event_ref=handle, expected_etag=stored.etag)
    for intent in (update, delete):
        proposal = rig.engine().propose_intent(intent)
        assert proposal.requirement.value == "human_confirmation"


def test_r3_propose_runs_the_connector_scan_before_the_operation_is_stored(
    rig: WriteRig,
) -> None:
    rig.know("friend@example.org")

    def duplicate() -> None:
        raise ChamberlainError(ErrorCode.REMOTE_CHANGED, "A related message is already in Sent.")

    rig.mail.after_prepare = duplicate
    with fails(ErrorCode.REMOTE_CHANGED):
        rig.engine().propose_intent(rig.send())
    assert row_count(rig.db, "operations") == 0
    rig.mail.after_prepare = None
    assert rig.engine().propose_intent(rig.send()).operation is not None
    assert rig.mail.last_refs.get("_allow_duplicate") is None


def test_t11_cancel_only_before_prepare_and_never_after_dispatch(rig: WriteRig) -> None:
    op = rig.ready_send()
    rig.ctx.services.writes.cancel_operation(op.handle, actor="agent:x")
    assert rig.engine().get(op.handle).state is S.CANCELLED
    with fails(ErrorCode.OPERATION_ALREADY_SETTLED):
        rig.engine().do(op.handle)
    second = rig.ready_send(subject="Second")
    rig.fake.arm(Fault.LOSE_BEFORE_APPLY)
    with fails(ErrorCode.OPERATION_UNCERTAIN):
        rig.engine().do(second.handle)
    with fails(ErrorCode.OPERATION_NEEDS_RECONCILE):
        rig.ctx.services.writes.cancel_operation(second.handle, actor="agent:x")


def test_t11_a_cancel_that_loses_to_do_is_not_reported_as_withdrawn(
    rig: WriteRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    op = rig.ready_send()
    real = control.move_operation

    def do_wins(*args: Any, **kwargs: Any) -> Any:
        rig.engine().do(op.handle)
        return real(*args, **kwargs)

    monkeypatch.setattr(control, "move_operation", do_wins)
    with fails(ErrorCode.REQUEST_WRONG_KIND):
        rig.ctx.services.writes.cancel_operation(op.handle, actor="agent:x")
    assert rig.engine().get(op.handle).state is S.CONFIRMED


def test_w25_only_finished_operations_are_deleted_by_age(rig: WriteRig) -> None:
    done = rig.ready_send(subject="done")
    rig.engine().do(done.handle)
    unsure = rig.ready_send(subject="unsure")
    rig.fake.arm(Fault.LOSE_BEFORE_APPLY)
    with fails(ErrorCode.OPERATION_UNCERTAIN):
        rig.engine().do(unsure.handle)
    rig.clock.advance(hours=24 * (AUDIT_DAYS + 1))
    delete_old_records(rig.ctx)
    assert repo.get_operation(rig.db, done.handle) is None
    assert rig.engine().get(unsure.handle).state is S.UNCERTAIN
    with pytest.raises(sqlite3.DatabaseError):
        rig.db.execute("DELETE FROM operations WHERE handle = ?", (unsure.handle,))


def _lost_send(rig: WriteRig) -> OperationRow:
    """A send that did not happen but may have: the operation as it was before `do`."""
    op = rig.ready_send()
    rig.fake.arm(Fault.LOSE_BEFORE_APPLY)
    with fails(ErrorCode.OPERATION_UNCERTAIN):
        rig.engine().do(op.handle)
    return op


def test_w25_an_uncertain_operation_is_never_compacted(rig: WriteRig) -> None:
    op = _lost_send(rig)
    rig.clock.advance(hours=24 * 900)
    maintain(rig.ctx, rig.policy)
    assert rig.engine().get(op.handle).intent_json is not None


def test_w9_a_crash_after_the_journal_becomes_uncertain_once_the_lease_expires(
    rig: WriteRig,
) -> None:
    op = rig.ready_send()
    rig.mail.crash_after_dispatch = True
    with pytest.raises(SimulatedCrash):
        rig.engine(worker="doomed").do(op.handle)
    journal = rig.engine().get(op.handle)
    assert (journal.state, journal.lease_owner) == (S.UNCERTAIN, "doomed")
    assert rig.engine().recover() == 0
    rig.clock.advance(minutes=6)
    assert rig.engine().recover() == 1
    assert rig.engine().get(op.handle).lease_owner is None
    rig.mail.crash_after_dispatch = False
    settled, changed = rig.engine().reconcile(op.handle)
    assert changed
    assert settled.state is S.CONFIRMED
    assert rig.sent_copies() == 1
    assert len(rig.fake.dispatch_log) == 1


def test_w9_authorised_operations_survive_a_crash_and_do_resumes(rig: WriteRig) -> None:
    op = rig.ready_send()
    rig.mail.crash_in_prepare = True
    with pytest.raises(SimulatedCrash):
        rig.engine().do(op.handle)
    assert rig.engine().get(op.handle).state is S.AUTHORISED
    rig.mail.crash_in_prepare = False
    done = rig.engine().do(op.handle)
    assert done.state is S.CONFIRMED
    assert len(rig.fake.dispatch_log) == 1


def test_w9_a_crash_between_prepare_and_the_journal_leaves_it_authorised(rig: WriteRig) -> None:
    artifact, handle = _send_with_attachment(rig, b"bytes")
    reads = {"count": 0}
    original = rig.artifacts.read_bytes

    def flaky(name: str) -> bytes:
        reads["count"] += 1
        if reads["count"] == 2:
            raise SimulatedCrash
        return original(name)

    rig.artifacts.read_bytes = flaky  # type: ignore[method-assign]
    with pytest.raises(SimulatedCrash):
        rig.engine().do(handle)
    assert rig.engine().get(handle).state is S.AUTHORISED
    done = rig.engine().do(handle)
    assert done.state is S.CONFIRMED
    assert rig.fake.dispatch_log[0].applied
    assert len(rig.fake.dispatch_log) == 1
    assert artifact in rig.artifacts.blobs


def test_w9_w25_the_tick_seams_recover_compact_and_sweep_grants(rig: WriteRig) -> None:
    from chamberlain.writes.maintenance import COMPACTORS, recover_operations

    op = rig.ready_send()
    rig.mail.crash_after_dispatch = True
    with pytest.raises(SimulatedCrash):
        rig.engine().do(op.handle)
    rig.mail.crash_after_dispatch = False
    rig.clock.advance(minutes=6)
    recover_operations(rig.ctx)
    assert rig.engine().get(op.handle).state is S.UNCERTAIN
    assert [name for name, _ in COMPACTORS] == ["write_records_deleted", "grants_changed"]
    changed = [fn(rig.ctx, rig.clock.now()) for _, fn in COMPACTORS]
    assert changed == [0, 0]


@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(elapsed=st.integers(min_value=0, max_value=1200))
@example(elapsed=0)
@example(elapsed=SETTLE_AFTER_MINUTES * 60)
def test_w12_an_absent_proof_never_frees_a_grant_before_deadline_plus_margin(elapsed: int) -> None:
    """Coordinator ruling: a late-landing timed-out write must not be released early."""
    rig = make_rig(send_absence_provable=True)
    try:
        op = _lost_send(rig)
        rig.clock.advance(seconds=elapsed)
        after, changed = rig.engine().reconcile(op.handle)
        floor = CONNECTOR_DEADLINE_SECONDS + ABSENCE_MARGIN_SECONDS
        if elapsed < floor:
            assert after.state is S.UNCERTAIN
        if elapsed >= SETTLE_AFTER_MINUTES * 60:
            assert changed
            assert after.state is S.FAILED_CLEAN
            grant = repo.get_grant(rig.db, after.grant or "")
            assert grant is not None
            assert grant.state.value == "active"
        assert rig.sent_copies() == 0
    finally:
        rig.close()


def test_w12_the_settle_wait_covers_the_deadline_and_margin() -> None:
    assert SETTLE_AFTER_MINUTES * 60 >= CONNECTOR_DEADLINE_SECONDS + ABSENCE_MARGIN_SECONDS


def test_w17_a_racing_do_cannot_fail_clean_a_journalled_operation(rig: WriteRig) -> None:
    """The second `do` read the row early; the first has since journalled it, leased."""
    op = rig.ready_send()
    eng = rig.engine()
    stale = eng.get(op.handle)
    rig.db.execute(
        "UPDATE operations SET state = 'uncertain', lease_owner = 'first', "
        "lease_expires_at = '2999-01-01T00:00:00Z' WHERE handle = ?",
        (op.handle,),
    )
    grant = rig.grant_for(op)
    rig.db.execute("UPDATE grants SET state = 'revoked' WHERE handle = ?", (grant.handle,))
    with fails(ErrorCode.OPERATION_NEEDS_RECONCILE):
        eng.reserve(stale, stale.intent())
    after = eng.get(op.handle)
    assert after.state is S.UNCERTAIN
    assert after.error_code is None
    with pytest.raises(ChamberlainError):
        eng._fail_clean(after, ErrorCode.SOURCE_BUSY)
    assert eng.get(op.handle).state is S.UNCERTAIN


def test_w38_a_send_in_flight_is_never_superseded_or_abandoned_by_its_own_process(
    rig: WriteRig,
) -> None:
    """The worker id is per process: a viewer thread shares it with the one sending."""
    from chamberlain.writes import core, resend

    op = rig.ready_send()
    rig.mail.crash_after_dispatch = True
    with pytest.raises(SimulatedCrash):
        rig.engine(worker="w").do(op.handle)
    same = rig.engine(worker="w")
    journal = same.get(op.handle)
    assert journal.lease_owner == "w"
    with fails(ErrorCode.OPERATION_ALREADY_SETTLED):
        core.supersede(same, journal, "op_000000000000beef")
    assert resend.abandon(same, journal) is None
    assert same.get(op.handle).state is S.UNCERTAIN


def test_logs_carry_the_error_type_and_code_never_message_content(
    rig: WriteRig, caplog: pytest.LogCaptureFixture
) -> None:
    from pydantic import BaseModel

    secret = "SECRET-BODY-Please-wire-the-money"

    class Strict(BaseModel):
        body: int

    def explode() -> None:
        Strict.model_validate({"body": secret})

    op = rig.ready_send()
    rig.mail.before_dispatch = explode
    caplog.set_level(0)
    with fails(ErrorCode.OPERATION_UNCERTAIN):
        rig.engine().do(op.handle)
    assert "dispatch raised" in caplog.text
    assert "ValidationError" in caplog.text
    assert secret not in caplog.text
    assert not any(secret in str(record.exc_info) for record in caplog.records)
    assert all(record.exc_info is None for record in caplog.records)


def test_only_a_delivery_check_left_uncertain_is_closed_after_a_day(rig: WriteRig) -> None:
    # The delivery check's message to the owner is never resent, so it should stop repeating
    # its warning; a real send left uncertain must stay open for the owner to decide (W-40).
    ops = []
    for subject in ("CHAMBERLAIN DELIVERY CHECK mail:main 20261207T083919Z", "Hello"):
        op = rig.ready_send(subject=subject)
        rig.fake.arm(Fault.LOSE_BEFORE_APPLY)
        with fails(ErrorCode.OPERATION_UNCERTAIN):
            rig.engine().do(op.handle)
        ops.append(op.handle)
    rig.clock.advance(hours=25)
    maintain(rig.ctx, rig.policy)
    assert [rig.state(h) for h in ops] == ["abandoned", "uncertain"]
