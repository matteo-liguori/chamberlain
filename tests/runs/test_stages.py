"""Which stage owns which event kind."""

from chamberlain.domain.events import EventKind
from chamberlain.runs.stages import REPORT, STAGE_OF, stage_of


def test_every_event_kind_has_a_stage_and_an_unknown_one_falls_back_to_the_report() -> None:
    assert [kind.value for kind in EventKind if kind.value not in STAGE_OF] == []
    assert stage_of("a.kind.nobody.placed") == REPORT
    # Kinds another branch adds are placed by their string value.
    assert stage_of("card.rotation_due") == "cards"
    assert stage_of("calendar.label_needed") == "calendar"
