"""The owner's read-state option for filing: on, filed mail is marked read (D1: no permission).

Fake world only.
"""

from chamberlain.domain.intents import MailMove
from chamberlain.domain.read_state import ReadStateConfig
from chamberlain.store.schema import READ_STATE_KEY, set_state
from support.write_rig import MAIL, WriteRig


def test_only_the_option_decides_whether_filing_marks_read_and_it_asks_for_nothing(
    rig: WriteRig,
) -> None:
    def file(message_id: str, *, agent_says: bool) -> None:
        handle = rig.seed_message(message_id)
        proposal = rig.engine().propose_intent(
            MailMove(source=MAIL, messages=(handle,), to_folder="f-archive", mark_read=agent_says)
        )
        assert proposal.ready
        assert proposal.operation is not None
        rig.engine().do(proposal.operation.handle)

    file("<a@x>", agent_says=True)
    options = ReadStateConfig(filing_marks_read=True).model_dump_json()
    set_state(rig.db, rig.clock, READ_STATE_KEY, options)
    file("<b@x>", agent_says=False)
    unread = {m.internet_message_id: m.unread for m in rig.fake.world.mail[MAIL]}
    assert unread == {"<a@x>": True, "<b@x>": False}
    assert rig.db.execute("SELECT count(*) FROM grants").fetchone()[0] == 0
