"""Opening the database and running transactions.

Contract: docs/contracts/09-storage.md (S-1, S-5, S-18).
"""

import re
import sqlite3
from collections.abc import (
    Callable,
    Generator,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
    Sized,
)
from contextlib import contextmanager
from pathlib import Path
from typing import Any, overload

DB_NAME = "chamberlain.sqlite3"
MEMORY = ":memory:"

# SQLite refuses a statement with too many `?` variables (999 in older builds), so a long
# `IN (...)` list is read in chunks of at most this many.
QUERY_CHUNK = 200

Params = Sequence[object] | Mapping[str, object]
"""Values for a statement's `?` marks (in order) or its `:name` marks (by name)."""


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


# --- reading rows -----------------------------------------------------------------------------


@overload
def fetch_one(db: sqlite3.Connection, sql: str, params: Params = ()) -> sqlite3.Row | None: ...
@overload
def fetch_one[T](
    db: sqlite3.Connection, sql: str, params: Params, build: Callable[[sqlite3.Row], T]
) -> T | None: ...
def fetch_one(
    db: sqlite3.Connection,
    sql: str,
    params: Params = (),
    build: Callable[[sqlite3.Row], Any] | None = None,
) -> Any:
    """The first row, passed through `build` when given; None when the query finds nothing."""
    row: sqlite3.Row | None = db.execute(sql, params).fetchone()
    if row is None or build is None:
        return row
    return build(row)


@overload
def fetch_all(db: sqlite3.Connection, sql: str, params: Params = ()) -> list[sqlite3.Row]: ...
@overload
def fetch_all[T](
    db: sqlite3.Connection, sql: str, params: Params, build: Callable[[sqlite3.Row], T]
) -> list[T]: ...
def fetch_all(
    db: sqlite3.Connection,
    sql: str,
    params: Params = (),
    build: Callable[[sqlite3.Row], Any] | None = None,
) -> list[Any]:
    """Every row, each passed through `build` when given."""
    rows: list[sqlite3.Row] = db.execute(sql, params).fetchall()
    return rows if build is None else [build(row) for row in rows]


def fetch_text(db: sqlite3.Connection, sql: str, params: Params = ()) -> str | None:
    """First column of the first row as text; None when there is no row or the value is NULL."""
    row = db.execute(sql, params).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def exists(db: sqlite3.Connection, sql: str, params: Params = ()) -> bool:
    """Whether the query (usually `SELECT 1 ... LIMIT 1`) finds a row."""
    return db.execute(sql, params).fetchone() is not None


# --- writing rows -----------------------------------------------------------------------------
#
# Table and column names are spliced into the statement, so they must be code literals. The
# helpers refuse anything that is not a plain name; values are always bound as parameters.
# sqlite3 binds a bool as 0/1 and a StrEnum as its value, so callers pass them as they are.

_NAME = re.compile(r"[a-z_][a-z0-9_]*")


def _name(identifier: str) -> str:
    assert _NAME.fullmatch(identifier), f"not a plain SQL name: {identifier!r}"
    return identifier


def _insert_sql(table: str, values: Mapping[str, object], verb: str = "INSERT") -> str:
    columns = ", ".join(_name(column) for column in values)
    return f"{verb} INTO {_name(table)} ({columns}) VALUES ({placeholders(values)})"


def insert(
    db: sqlite3.Connection,
    table: str,
    values: Mapping[str, object],
    *,
    or_ignore: bool = False,
) -> sqlite3.Cursor:
    """INSERT one row. With `or_ignore`, a row that would break a constraint is skipped
    (`rowcount` 0). Otherwise a constraint error is raised."""
    verb = "INSERT OR IGNORE" if or_ignore else "INSERT"
    return db.execute(_insert_sql(table, values, verb), tuple(values.values()))


def insert_many(
    db: sqlite3.Connection,
    table: str,
    columns: Sequence[str],
    rows: Iterable[Sequence[object]],
    *,
    or_ignore: bool = False,
) -> None:
    """INSERT many rows that share their columns."""
    verb = "INSERT OR IGNORE" if or_ignore else "INSERT"
    sql = _insert_sql(table, dict.fromkeys(columns), verb)
    db.executemany(sql, rows)


def insert_if_absent(
    db: sqlite3.Connection, table: str, values: Mapping[str, object], key: Sequence[str]
) -> sqlite3.Cursor:
    """INSERT ... ON CONFLICT (key) DO NOTHING: only a clash on `key` is skipped."""
    sql = f"{_insert_sql(table, values)} ON CONFLICT ({_key(key)}) DO NOTHING"
    return db.execute(sql, tuple(values.values()))


def upsert(
    db: sqlite3.Connection, table: str, values: Mapping[str, object], key: Sequence[str]
) -> sqlite3.Cursor:
    """INSERT, or on a clash on `key` overwrite every other column with the new values."""
    changed = ", ".join(f"{c} = excluded.{c}" for c in values if c not in key)
    sql = f"{_insert_sql(table, values)} ON CONFLICT ({_key(key)}) DO UPDATE SET {changed}"
    return db.execute(sql, tuple(values.values()))


def _key(key: Sequence[str]) -> str:
    return ", ".join(_name(column) for column in key)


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
