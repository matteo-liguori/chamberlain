"""What the store holds, read for assertions."""

import sqlite3
from dataclasses import fields

from chamberlain.writes.repo import AuditRow


def audit_rows(db: sqlite3.Connection) -> list[AuditRow]:
    rows = db.execute("SELECT * FROM audit_log ORDER BY seq")
    return [AuditRow(**{f.name: row[f.name] for f in fields(AuditRow)}) for row in rows]


def row_count(db: sqlite3.Connection, table: str) -> int:
    return int(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
