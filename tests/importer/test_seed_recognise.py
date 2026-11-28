"""Recognition hint seeding through the real CLI, using synthetic SQLite stores."""

import json
import sqlite3
from contextlib import closing
from io import StringIO
from pathlib import Path

from old_fixture import SCHEMA

from chamberlain.domain.timefmt import ts
from chamberlain.importer.convert import derive
from chamberlain.limits import CARD_RECOGNISE_MAX
from chamberlain.memory import repo
from chamberlain.ports.clock import ManualClock
from chamberlain.store.db import DB_NAME, connect
from chamberlain.store.migrate import migrate
from chamberlain.surface.cli import main


def _old(path: Path, cases: list[tuple[str, str, dict[str, object]]]) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA + "PRAGMA user_version = 9;")
        db.executemany(
            "INSERT INTO cases VALUES (?, ?, '', 'open', 1, '', ?)",
            [(case, title, json.dumps(details)) for case, title, details in cases],
        )


def _store(data_root: Path, clock: ManualClock) -> Path:
    data_root.mkdir()
    path = data_root / DB_NAME
    with closing(connect(path)) as db:
        migrate(db, clock, backup_dir=None)
    return path


def _card(
    db: sqlite3.Connection, handle: str, title: str, now: str, *, recognise: str = ""
) -> None:
    repo.insert_card(
        db,
        handle=handle,
        title=title,
        goal="A durable goal",
        position="The current position",
        rules="A standing instruction",
        recognise=recognise,
        over_cap=False,
        review_at="2026-12-08T00:00:00Z",
        now=now,
    )


def _cards(path: Path) -> dict[str, dict[str, object]]:
    with closing(connect(path)) as db:
        return {
            str(row["handle"]): dict(row) for row in repo.search(db, "cards", text=None, limit=-1)
        }


def test_seed_previews_maps_and_backs_up_before_writing(
    data_root: Path, tmp_path: Path, clock: ManualClock
) -> None:
    source = tmp_path / "monitor.db"
    _old(
        source,
        [
            (
                "imported",
                "Original title",
                {
                    "aliases": ["Fictional Agency", "A" * 250],
                    "match_keys": {"references": ["REF-819235"]},
                },
            ),
            ("fallback", "Exact title", {"aliases": ["Alternate name"]}),
            ("existing", "Existing hint", {"aliases": ["Old name"]}),
            ("closed", "Closed card", {"aliases": ["No longer needed"]}),
            ("ambiguous-a", "Shared title", {"aliases": ["One organisation"]}),
            ("ambiguous-b", "Shared title", {"aliases": ["Another organisation"]}),
        ],
    )
    path = _store(data_root, clock)
    imported, existing, closed = (derive("card", key) for key in ("imported", "existing", "closed"))
    now = ts(clock.now())
    with closing(connect(path)) as db:
        _card(db, imported, "Renamed in v2", now)
        _card(db, "card_original_title", "Original title", now)
        _card(db, "card_fallback", "Exact title", now)
        _card(db, existing, "Existing hint", now, recognise="Current hint")
        _card(db, closed, "Closed card", now)
        _card(db, "card_ambiguous", "Shared title", now)
        repo.close_card(db, closed, "Finished", now, now)

    source_bytes = source.read_bytes()
    expected = _cards(path)
    before = path.read_bytes()
    command = ["--data", str(data_root), "cards", "seed-recognise", "--from-v1", str(source)]
    preview = StringIO()
    assert main(command, preview) == 0
    plan = json.loads(preview.getvalue())
    assert plan["dry_run"]
    assert (plan["matched_by_import"], plan["matched_by_title"]) == (2, 1)
    assert set(plan["candidates"]) == {imported, "card_fallback"}
    assert plan["backup"] is None
    assert path.read_bytes() == before
    assert list(data_root.iterdir()) == [path]

    applied = StringIO()
    assert main([*command, "--apply"], applied) == 0
    report = json.loads(applied.getvalue())
    assert report["updated"] == 2
    assert _cards(Path(report["backup"])) == expected
    actual = _cards(path)
    hint = str(actual[imported]["recognise"])
    assert hint.startswith("REF-819235; Fictional Agency; ")
    assert len(hint) == CARD_RECOGNISE_MAX
    assert actual["card_fallback"]["recognise"] == "Alternate name"
    assert set(actual) == set(expected)
    for handle, card in actual.items():
        if handle in plan["candidates"]:
            assert card["version"] == 2
            for field, value in expected[handle].items():
                if field not in {"recognise", "updated_at", "version"}:
                    assert card[field] == value
        else:
            assert card == expected[handle]
    assert source.read_bytes() == source_bytes

    repeated = StringIO()
    assert main([*command, "--apply"], repeated) == 0
    result = json.loads(repeated.getvalue())
    assert result["updated"] == 0
    assert result["backup"] is None
    assert _cards(path) == actual


def test_seed_cannot_write_when_a_backup_cannot_be_saved(
    data_root: Path, tmp_path: Path, clock: ManualClock
) -> None:
    source = tmp_path / "monitor.db"
    _old(source, [("imported", "Matter", {"aliases": ["A fictional alias"]})])
    path = _store(data_root, clock)
    handle = derive("card", "imported")
    with closing(connect(path)) as db:
        _card(db, handle, "Matter", ts(clock.now()))
    (data_root / "backups").write_text("This file blocks the backup directory.")
    before = _cards(path)
    out = StringIO()
    command = ["--data", str(data_root), "cards", "seed-recognise", "--from-v1", str(source)]
    assert main([*command, "--apply"], out) == 1
    assert json.loads(out.getvalue())["error"]["code"] == "store.migration_failed"
    assert _cards(path) == before
