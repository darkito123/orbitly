"""Storage for day changes (leave, extra shifts, swaps ...) in a small SQLite file.

user_id is already part of the table so accounts can be added in step 2 without
reshaping the data. For now everything belongs to user 1 (Joseph).
"""

from __future__ import annotations

import os
import sqlite3
from datetime import date, time
from typing import Optional

from .rotation import DayException

DB_PATH = os.environ.get("ORBITLY_DB", "orbitly.db")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS day_exceptions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL DEFAULT 1,
    day        TEXT    NOT NULL,
    kind       TEXT    NOT NULL,
    reason     TEXT,
    label      TEXT,
    shift_kind TEXT,
    start      TEXT,
    end        TEXT,
    note       TEXT,
    created_at TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_day_exceptions_user_day ON day_exceptions (user_id, day);
"""


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def _hhmm(value: Optional[time]) -> Optional[str]:
    return value.strftime("%H:%M") if value else None


def _parse(value: Optional[str]) -> Optional[time]:
    if not value:
        return None
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


def _row_to_exception(row: sqlite3.Row) -> DayException:
    return DayException(
        id=row["id"],
        day=date.fromisoformat(row["day"]),
        kind=row["kind"],
        reason=row["reason"],
        label=row["label"],
        shift_kind=row["shift_kind"],
        start=_parse(row["start"]),
        end=_parse(row["end"]),
        note=row["note"],
    )


def add_exception(conn: sqlite3.Connection, exc: DayException, user_id: int = 1) -> DayException:
    cursor = conn.execute(
        "INSERT INTO day_exceptions (user_id, day, kind, reason, label, shift_kind, start, end, note)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            user_id,
            exc.day.isoformat(),
            exc.kind,
            exc.reason,
            exc.label,
            exc.shift_kind,
            _hhmm(exc.start),
            _hhmm(exc.end),
            exc.note,
        ),
    )
    conn.commit()
    exc.id = cursor.lastrowid
    return exc


def list_exceptions(
    conn: sqlite3.Connection,
    user_id: int = 1,
    start: Optional[date] = None,
    end: Optional[date] = None,
) -> list:
    sql = "SELECT * FROM day_exceptions WHERE user_id = ?"
    params: list = [user_id]
    if start:
        sql += " AND day >= ?"
        params.append(start.isoformat())
    if end:
        sql += " AND day <= ?"
        params.append(end.isoformat())
    sql += " ORDER BY day, id"
    return [_row_to_exception(row) for row in conn.execute(sql, params)]


def delete_exception(conn: sqlite3.Connection, exception_id: int, user_id: int = 1) -> bool:
    """Undo a day change. Returns False if there was nothing to delete."""
    cursor = conn.execute(
        "DELETE FROM day_exceptions WHERE id = ? AND user_id = ?", (exception_id, user_id)
    )
    conn.commit()
    return cursor.rowcount > 0
