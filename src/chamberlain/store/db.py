"""Opening the database and running transactions.

Contract: docs/contracts/09-storage.md (S-1, S-5, S-18).
"""

import sqlite3
from collections.abc import Generator, Iterable, Iterator, Sized
from contextlib import contextmanager
from pathlib import Path

DB_NAME = "chamberlain.sqlite3"
MEMORY = ":memory:"

# SQLite refuses a statement with too many `?` variables (999 in older builds), so a long
# `IN (...)` list is read in chunks of at most this many.
QUERY_CHUNK = 200


def placeholders(count_or_items: int | Sized) -> str:
    """`?, ?, ?` for an `IN (...)` list: one mark per item, or `n` marks."""
    count = count_or_items if isinstance(count_or_items, int) else len(count_or_items)
    return ", ".join("?" * count)


def chunked[T](items: list[T], size: int = QUERY_CHUNK) -> Iterator[list[T]]:
    """Slices of at most `size`, to keep each `IN (...)` under SQLite's variable limit."""
    for start in range(0, len(items), size):
        yield items[start : start + size]


def scalar(db: sqlite3.Connection, sql: str, params: Iterable[object] = ()) -> int:
    """First column of the first row as an int; 0 when there is none."""
    row = db.execute(sql, tuple(params)).fetchone()
    return 0 if row is None or row[0] is None else int(row[0])


def integrity_ok(connection: sqlite3.Connection) -> bool:
    """SQLite's quick check: a copy that fails it is not worth keeping as a backup."""
    return connection.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"


def connect(path: Path | str, *, must_exist: bool = False) -> sqlite3.Connection:
    """Open the store with the pragmas every caller relies on (S-1).

    The connection is in autocommit mode; use `transaction` for writes.
    With `must_exist`, SQLite opens the existing file without creating a replacement.
    """
    name = Path(path).resolve().as_uri() + "?mode=rw" if must_exist else str(path)
    connection = sqlite3.connect(name, uri=must_exist, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    if str(path) != MEMORY:
        connection.execute("PRAGMA journal_mode = WAL")
    return connection


@contextmanager
def transaction(connection: sqlite3.Connection) -> Generator[sqlite3.Connection]:
    """One logical change, all or nothing (S-5). Nested use joins the outer one."""
    if connection.in_transaction:
        yield connection
        return
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield connection
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")


def table_names(connection: sqlite3.Connection) -> set[str]:
    """User tables, without SQLite's own."""
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    )
    return {row["name"] for row in rows}
