"""Backfill empty recognition hints from the archived v1 case database."""

import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import mkdtemp
from typing import cast

from chamberlain.dataroot import refuse_inside_checkout
from chamberlain.domain.cards import card_over_cap
from chamberlain.domain.timefmt import ts
from chamberlain.importer.convert import derive, shorten
from chamberlain.importer.old import OldCase, read_case_database
from chamberlain.limits import CARD_RECOGNISE_MAX
from chamberlain.memory import repo
from chamberlain.memory.caps import caps_for
from chamberlain.memory.cards import CardService
from chamberlain.ports.clock import Clock
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import DB_NAME, MEMORY, connect, transaction
from chamberlain.store.migrate import discover, pending
from chamberlain.store.snapshot import SnapshotError, backup_readonly


@dataclass(frozen=True)
class SeedReport:
    open_cards: int
    matched_by_import: int
    matched_by_title: int
    without_v1_mapping: int
    without_v1_hint: int
    kept_existing: int
    candidates: tuple[str, ...]
    updated: int = 0
    backup: str | None = None


def _terms(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [" ".join(term.split()) for term in cast(list[object], value) if isinstance(term, str)]


def _hint(case: OldCase) -> str:
    value: object = case.details.get("match_keys")
    keys = cast(dict[str, object], value) if isinstance(value, dict) else {}
    # Keep the identifying references and aliases first when space is tight.
    terms = [
        *_terms(keys.get("references")),
        *_terms(case.details.get("aliases")),
        *_terms(keys.get("conversation_ids")),
        *_terms(keys.get("sources")),
    ]
    return shorten("; ".join(dict.fromkeys(term for term in terms if term)), CARD_RECOGNISE_MAX)


def _plan(db: sqlite3.Connection, cases: list[OldCase]) -> tuple[SeedReport, dict[str, str]]:
    if pending(db, discover()):
        raise ChamberlainError(
            ErrorCode.STORE_MIGRATION_FAILED,
            "The selected store needs a schema upgrade before seeding card hints.",
            fix="Run chamberlain config migrate --apply against the selected data root first.",
        )
    cards = repo.search(db, "cards", text=None, limit=-1)
    card_handles = {str(card["handle"]) for card in cards}
    title_count = Counter(str(card["title"]) for card in cards)
    imported: dict[str, OldCase] = {}
    by_title: dict[str, list[OldCase]] = defaultdict(list)
    for case in cases:
        handle = derive("card", case.id)
        if handle in card_handles:
            imported[handle] = case
        else:
            by_title[case.title].append(case)

    counts: Counter[str] = Counter()
    changes: dict[str, str] = {}
    for card in cards:
        if card["state"] != "open":
            continue
        counts["open"] += 1
        handle, title = str(card["handle"]), str(card["title"])
        case = imported.get(handle)
        if case is not None:
            counts["import"] += 1
        elif title_count[title] == 1 and len(by_title[title]) == 1:
            case = by_title[title][0]
            counts["title"] += 1
        if card["recognise"]:
            counts["existing"] += 1
        elif case is not None:
            # A closed v1 case can retain details even if its v2 card was since reopened.
            hint = _hint(case) if case.status == "open" else ""
            if hint:
                changes[handle] = hint
            else:
                counts["no_hint"] += 1

    return SeedReport(
        open_cards=counts["open"],
        matched_by_import=counts["import"],
        matched_by_title=counts["title"],
        without_v1_mapping=counts["open"] - counts["import"] - counts["title"],
        without_v1_hint=counts["no_hint"],
        kept_existing=counts["existing"],
        candidates=tuple(changes),
    ), changes


def _backup(path: Path) -> Path:
    parent = refuse_inside_checkout(path.parent / "backups")
    parent.mkdir(exist_ok=True)
    folder = Path(mkdtemp(prefix="seed-recognise-", dir=parent))
    backup = folder / DB_NAME
    staged = backup.with_suffix(".staged")
    try:
        with closing(sqlite3.connect(staged)) as copy:
            backup_readonly(path, copy)
            if copy.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                raise SnapshotError("The pre-seed backup did not pass SQLite's integrity check.")
        return staged.replace(backup)
    except (OSError, sqlite3.Error, SnapshotError):
        staged.unlink(missing_ok=True)
        folder.rmdir()
        raise


def seed_recognise(data_root: Path, v1_path: Path, clock: Clock, *, apply: bool) -> SeedReport:
    """Preview from a read-only snapshot, or lock, back up and update the selected store."""
    path = refuse_inside_checkout(data_root) / DB_NAME
    cases = read_case_database(v1_path)
    try:
        if not apply:
            with closing(connect(MEMORY)) as copy:
                backup_readonly(path, copy)
                return _plan(copy, cases)[0]

        with closing(connect(path, must_exist=True)) as db, transaction(db):
            report, changes = _plan(db, cases)
            if not changes:
                return report
            backup = _backup(path)
            now = ts(clock.now())
            service = CardService(db, clock)
            for handle, hint in changes.items():
                card = service.view(handle)
                seeded = card.model_copy(update={"recognise": hint, "version": card.version + 1})
                over_cap = card_over_cap(seeded, caps_for(db, handle).card)
                if not repo.seed_card_recognise(db, handle, hint, now, over_cap=over_cap):
                    raise ChamberlainError(
                        ErrorCode.CARD_VERSION_CONFLICT,
                        "A card became unavailable during the seed operation.",
                        fix="Run the seed preview again.",
                    )
            return replace(report, updated=len(changes), backup=str(backup))
    except (OSError, sqlite3.Error, SnapshotError) as error:
        raise ChamberlainError(
            ErrorCode.STORE_MIGRATION_FAILED,
            "The card recognition seed could not access or back up the selected store.",
            detail=str(error)[:300],
        ) from error
