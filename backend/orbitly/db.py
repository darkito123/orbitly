"""Storage in a small SQLite file: day changes, one-off items, repeating series and skips.

user_id is already part of every table so accounts can be added later without
reshaping the data. For now everything belongs to user 1 (Joseph).
"""

from __future__ import annotations

import os
import sqlite3
from datetime import date, datetime, time
from typing import Optional

from .events import Event, Series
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

CREATE TABLE IF NOT EXISTS events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL DEFAULT 1,
    day          TEXT    NOT NULL,
    kind         TEXT    NOT NULL,
    title        TEXT    NOT NULL,
    start        TEXT    NOT NULL,
    end          TEXT    NOT NULL,
    needs_office INTEGER NOT NULL DEFAULT 0,
    source       TEXT    NOT NULL DEFAULT 'manual',
    created_at   TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_events_user_day ON events (user_id, day);

CREATE TABLE IF NOT EXISTS event_series (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL DEFAULT 1,
    kind         TEXT    NOT NULL,
    title        TEXT    NOT NULL,
    start_day    TEXT    NOT NULL,
    start        TEXT    NOT NULL,
    end          TEXT    NOT NULL,
    every_weeks  INTEGER NOT NULL DEFAULT 1,
    until_day    TEXT,
    count        INTEGER,
    needs_office INTEGER NOT NULL DEFAULT 0,
    optional     INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS event_skips (
    series_id INTEGER NOT NULL,
    day       TEXT    NOT NULL,
    PRIMARY KEY (series_id, day)
);
"""


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns that older databases do not have yet."""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(events)")}
    if "optional" not in columns:
        conn.execute("ALTER TABLE events ADD COLUMN optional INTEGER NOT NULL DEFAULT 0")
        conn.commit()


def _hhmm(value: Optional[time]) -> Optional[str]:
    return value.strftime("%H:%M") if value else None


def _parse(value: Optional[str]) -> Optional[time]:
    if not value:
        return None
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


# --- day changes -------------------------------------------------------------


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


def update_exception(conn: sqlite3.Connection, exception_id: int, exc: DayException, user_id: int = 1) -> bool:
    cursor = conn.execute(
        "UPDATE day_exceptions SET day = ?, kind = ?, reason = ?, label = ?, shift_kind = ?,"
        " start = ?, end = ?, note = ? WHERE id = ? AND user_id = ?",
        (
            exc.day.isoformat(),
            exc.kind,
            exc.reason,
            exc.label,
            exc.shift_kind,
            _hhmm(exc.start),
            _hhmm(exc.end),
            exc.note,
            exception_id,
            user_id,
        ),
    )
    conn.commit()
    exc.id = exception_id
    return cursor.rowcount > 0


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


# --- one-off meetings and life items -----------------------------------------


def _row_to_event(row: sqlite3.Row) -> Event:
    return Event(
        id=row["id"],
        day=date.fromisoformat(row["day"]),
        kind=row["kind"],
        title=row["title"],
        start=datetime.fromisoformat(row["start"]),
        end=datetime.fromisoformat(row["end"]),
        needs_office=bool(row["needs_office"]),
        optional=bool(row["optional"]),
        source=row["source"],
    )


def add_event(conn: sqlite3.Connection, event: Event, user_id: int = 1) -> Event:
    cursor = conn.execute(
        "INSERT INTO events (user_id, day, kind, title, start, end, needs_office, optional, source)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            user_id,
            event.day.isoformat(),
            event.kind,
            event.title,
            event.start.isoformat(),
            event.end.isoformat(),
            1 if event.needs_office else 0,
            1 if event.optional else 0,
            event.source,
        ),
    )
    conn.commit()
    event.id = cursor.lastrowid
    return event


def update_event(conn: sqlite3.Connection, event_id: int, event: Event, user_id: int = 1) -> bool:
    cursor = conn.execute(
        "UPDATE events SET day = ?, kind = ?, title = ?, start = ?, end = ?, needs_office = ?, optional = ?"
        " WHERE id = ? AND user_id = ?",
        (
            event.day.isoformat(),
            event.kind,
            event.title,
            event.start.isoformat(),
            event.end.isoformat(),
            1 if event.needs_office else 0,
            1 if event.optional else 0,
            event_id,
            user_id,
        ),
    )
    conn.commit()
    event.id = event_id
    return cursor.rowcount > 0


def list_events(
    conn: sqlite3.Connection,
    user_id: int = 1,
    start: Optional[date] = None,
    end: Optional[date] = None,
) -> list:
    sql = "SELECT * FROM events WHERE user_id = ?"
    params: list = [user_id]
    if start:
        sql += " AND day >= ?"
        params.append(start.isoformat())
    if end:
        sql += " AND day <= ?"
        params.append(end.isoformat())
    sql += " ORDER BY day, start, id"
    return [_row_to_event(row) for row in conn.execute(sql, params)]


def delete_event(conn: sqlite3.Connection, event_id: int, user_id: int = 1) -> bool:
    cursor = conn.execute("DELETE FROM events WHERE id = ? AND user_id = ?", (event_id, user_id))
    conn.commit()
    return cursor.rowcount > 0


# --- repeating series --------------------------------------------------------


def _row_to_series(row: sqlite3.Row) -> Series:
    return Series(
        id=row["id"],
        kind=row["kind"],
        title=row["title"],
        start_day=date.fromisoformat(row["start_day"]),
        start=_parse(row["start"]),
        end=_parse(row["end"]),
        every_weeks=row["every_weeks"],
        until=date.fromisoformat(row["until_day"]) if row["until_day"] else None,
        count=row["count"],
        needs_office=bool(row["needs_office"]),
        optional=bool(row["optional"]),
    )


def add_series(conn: sqlite3.Connection, series: Series, user_id: int = 1) -> Series:
    cursor = conn.execute(
        "INSERT INTO event_series (user_id, kind, title, start_day, start, end, every_weeks, until_day, count, needs_office, optional)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            user_id,
            series.kind,
            series.title,
            series.start_day.isoformat(),
            _hhmm(series.start),
            _hhmm(series.end),
            series.every_weeks,
            series.until.isoformat() if series.until else None,
            series.count,
            1 if series.needs_office else 0,
            1 if series.optional else 0,
        ),
    )
    conn.commit()
    series.id = cursor.lastrowid
    return series


def get_series(conn: sqlite3.Connection, series_id: int, user_id: int = 1) -> Optional[Series]:
    row = conn.execute("SELECT * FROM event_series WHERE id = ? AND user_id = ?", (series_id, user_id)).fetchone()
    return _row_to_series(row) if row else None


def update_series(conn: sqlite3.Connection, series_id: int, series: Series, user_id: int = 1) -> bool:
    cursor = conn.execute(
        "UPDATE event_series SET kind = ?, title = ?, start = ?, end = ?, every_weeks = ?, until_day = ?,"
        " count = ?, needs_office = ?, optional = ? WHERE id = ? AND user_id = ?",
        (
            series.kind,
            series.title,
            _hhmm(series.start),
            _hhmm(series.end),
            series.every_weeks,
            series.until.isoformat() if series.until else None,
            series.count,
            1 if series.needs_office else 0,
            1 if series.optional else 0,
            series_id,
            user_id,
        ),
    )
    conn.commit()
    series.id = series_id
    return cursor.rowcount > 0


def list_series(conn: sqlite3.Connection, user_id: int = 1, until: Optional[date] = None) -> list:
    """All series that have started on or before `until` (all of them if not given)."""
    sql = "SELECT * FROM event_series WHERE user_id = ?"
    params: list = [user_id]
    if until:
        sql += " AND start_day <= ?"
        params.append(until.isoformat())
    sql += " ORDER BY id"
    return [_row_to_series(row) for row in conn.execute(sql, params)]


def delete_series(conn: sqlite3.Connection, series_id: int, user_id: int = 1) -> bool:
    cursor = conn.execute("DELETE FROM event_series WHERE id = ? AND user_id = ?", (series_id, user_id))
    if cursor.rowcount:
        conn.execute("DELETE FROM event_skips WHERE series_id = ?", (series_id,))
    conn.commit()
    return cursor.rowcount > 0


def add_skip(conn: sqlite3.Connection, series_id: int, day: date) -> None:
    conn.execute("INSERT OR IGNORE INTO event_skips (series_id, day) VALUES (?, ?)", (series_id, day.isoformat()))
    conn.commit()


def remove_skip(conn: sqlite3.Connection, series_id: int, day: date) -> bool:
    cursor = conn.execute("DELETE FROM event_skips WHERE series_id = ? AND day = ?", (series_id, day.isoformat()))
    conn.commit()
    return cursor.rowcount > 0


def list_skips(conn: sqlite3.Connection, series_ids: list) -> dict:
    """series_id -> set of skipped days."""
    skips: dict = {sid: set() for sid in series_ids}
    if not series_ids:
        return skips
    marks = ",".join("?" for _ in series_ids)
    for row in conn.execute(f"SELECT series_id, day FROM event_skips WHERE series_id IN ({marks})", series_ids):
        skips[row["series_id"]].add(date.fromisoformat(row["day"]))
    return skips


# --- everything ----------------------------------------------------------------


def delete_all_user_data(conn: sqlite3.Connection, user_id: int = 1) -> dict:
    """Remove everything the user entered. Returns how many of each."""
    series_ids = [row["id"] for row in conn.execute("SELECT id FROM event_series WHERE user_id = ?", (user_id,))]
    for series_id in series_ids:
        conn.execute("DELETE FROM event_skips WHERE series_id = ?", (series_id,))
    series = conn.execute("DELETE FROM event_series WHERE user_id = ?", (user_id,)).rowcount
    changes = conn.execute("DELETE FROM day_exceptions WHERE user_id = ?", (user_id,)).rowcount
    events = conn.execute("DELETE FROM events WHERE user_id = ?", (user_id,)).rowcount
    conn.commit()
    return {"day_changes": changes, "events": events, "series": series}
