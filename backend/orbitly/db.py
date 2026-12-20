"""Storage in a small SQLite file: day changes, one-off items, repeating series and skips.

user_id is already part of every table so accounts can be added later without
reshaping the data. For now everything belongs to user 1 (Joseph).
"""

from __future__ import annotations

import os
import json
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

CREATE TABLE IF NOT EXISTS rotations (
    user_id    INTEGER PRIMARY KEY,
    config     TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS users (
    id         INTEGER PRIMARY KEY,
    provider   TEXT NOT NULL,
    subject    TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (provider, subject)
);

CREATE TABLE IF NOT EXISTS outlook_links (
    user_id       INTEGER PRIMARY KEY,
    refresh_token TEXT NOT NULL,
    state         TEXT NOT NULL DEFAULT 'ok',
    connected_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_sync     TEXT
);

CREATE TABLE IF NOT EXISTS reports (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    subject     TEXT    NOT NULL,
    body        TEXT    NOT NULL,
    created_at  TEXT    NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'received',
    ticket_id   TEXT,
    case_json   TEXT,
    send_error  TEXT,
    reply       TEXT,
    replied_at  TEXT
);

CREATE TABLE IF NOT EXISTS report_messages (
    id         INTEGER PRIMARY KEY,
    report_id  INTEGER NOT NULL,
    author     TEXT    NOT NULL,   -- "user" or "owner"
    text       TEXT    NOT NULL,
    created_at TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS report_attachments (
    id         INTEGER PRIMARY KEY,
    report_id  INTEGER NOT NULL,
    message_id INTEGER,            -- NULL: sent with the first message of the report
    mime       TEXT    NOT NULL,
    data       BLOB    NOT NULL,
    created_at TEXT    NOT NULL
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
    # A reply from the first version of reports becomes a message in the thread (once).
    conn.execute(
        "INSERT INTO report_messages (report_id, author, text, created_at) "
        "SELECT id, 'owner', reply, COALESCE(replied_at, created_at) FROM reports r "
        "WHERE reply IS NOT NULL AND NOT EXISTS (SELECT 1 FROM report_messages m WHERE m.report_id = r.id AND m.author = 'owner')"
    )
    report_columns = {row["name"] for row in conn.execute("PRAGMA table_info(reports)")}
    if "closed_at" not in report_columns:
        conn.execute("ALTER TABLE reports ADD COLUMN closed_at TEXT")
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(events)")}
    if "optional" not in columns:
        conn.execute("ALTER TABLE events ADD COLUMN optional INTEGER NOT NULL DEFAULT 0")
        conn.commit()
    user_columns = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
    for column in ("name", "picture"):
        if column not in user_columns:
            conn.execute(f"ALTER TABLE users ADD COLUMN {column} TEXT")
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


def add_exception(conn: sqlite3.Connection, exc: DayException, user_id: int) -> DayException:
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


def update_exception(conn: sqlite3.Connection, exception_id: int, exc: DayException, user_id: int) -> bool:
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
    user_id: int,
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


def delete_exception(conn: sqlite3.Connection, exception_id: int, user_id: int) -> bool:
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


def add_event(conn: sqlite3.Connection, event: Event, user_id: int) -> Event:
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


def update_event(conn: sqlite3.Connection, event_id: int, event: Event, user_id: int) -> bool:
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
    user_id: int,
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


def delete_event(conn: sqlite3.Connection, event_id: int, user_id: int) -> bool:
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


def add_series(conn: sqlite3.Connection, series: Series, user_id: int) -> Series:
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


def get_series(conn: sqlite3.Connection, series_id: int, user_id: int) -> Optional[Series]:
    row = conn.execute("SELECT * FROM event_series WHERE id = ? AND user_id = ?", (series_id, user_id)).fetchone()
    return _row_to_series(row) if row else None


def update_series(conn: sqlite3.Connection, series_id: int, series: Series, user_id: int) -> bool:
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


def list_series(conn: sqlite3.Connection, user_id: int, until: Optional[date] = None) -> list:
    """All series that have started on or before `until` (all of them if not given)."""
    sql = "SELECT * FROM event_series WHERE user_id = ?"
    params: list = [user_id]
    if until:
        sql += " AND start_day <= ?"
        params.append(until.isoformat())
    sql += " ORDER BY id"
    return [_row_to_series(row) for row in conn.execute(sql, params)]


def delete_series(conn: sqlite3.Connection, series_id: int, user_id: int) -> bool:
    cursor = conn.execute("DELETE FROM event_series WHERE id = ? AND user_id = ?", (series_id, user_id))
    if cursor.rowcount:
        conn.execute("DELETE FROM event_skips WHERE series_id = ?", (series_id,))
    conn.commit()
    return cursor.rowcount > 0


def add_skip(conn: sqlite3.Connection, series_id: int, day: date, user_id: int) -> bool:
    """Remove one day of a repeating meeting. False if the series is not yours."""
    if get_series(conn, series_id, user_id) is None:
        return False
    conn.execute("INSERT OR IGNORE INTO event_skips (series_id, day) VALUES (?, ?)", (series_id, day.isoformat()))
    conn.commit()
    return True


def remove_skip(conn: sqlite3.Connection, series_id: int, day: date, user_id: int) -> bool:
    """Bring a removed day back. False if the series is not yours or the day was not removed."""
    if get_series(conn, series_id, user_id) is None:
        return False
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


# --- accounts ----------------------------------------------------------------
# A user is only a provider name ("google", "microsoft") and the stable id that
# provider gives us. No email, no name, no password.
#
# Data saved before sign-in existed belongs to user 1. Real accounts start at 2,
# and the first real (not "dev") account takes over user 1's data, once.


def find_user(conn: sqlite3.Connection, provider: str, subject: str) -> Optional[int]:
    row = conn.execute("SELECT id FROM users WHERE provider = ? AND subject = ?", (provider, subject)).fetchone()
    return row["id"] if row else None


def user_exists(conn: sqlite3.Connection, user_id: int) -> bool:
    return conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone() is not None


def set_profile(conn: sqlite3.Connection, user_id: int, name: Optional[str], picture: Optional[str]) -> None:
    """Keep the display name and photo address the sign-in gave us (only to show them back to this user)."""
    conn.execute("UPDATE users SET name = ?, picture = ? WHERE id = ?", (name, picture, user_id))
    conn.commit()


def get_profile(conn: sqlite3.Connection, user_id: int) -> dict:
    row = conn.execute("SELECT name, picture FROM users WHERE id = ?", (user_id,)).fetchone()
    return {"name": row["name"], "picture": row["picture"]} if row else {"name": None, "picture": None}


def real_user_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM users WHERE provider NOT IN ('dev', 'demo')").fetchone()[0]


def create_user(conn: sqlite3.Connection, provider: str, subject: str) -> int:
    """Make an account. The first real account also takes over the data saved before sign-in."""
    try:
        first_real = provider not in ("dev", "demo") and real_user_count(conn) == 0
        new_id = conn.execute("SELECT COALESCE(MAX(id), 1) + 1 FROM users").fetchone()[0]
        conn.execute("INSERT INTO users (id, provider, subject) VALUES (?, ?, ?)", (new_id, provider, subject))
        if first_real:
            for table in ("day_exceptions", "events", "event_series"):
                conn.execute(f"UPDATE {table} SET user_id = ? WHERE user_id = 1", (new_id,))
        conn.commit()
        return new_id
    except sqlite3.IntegrityError:
        conn.rollback()
        existing = find_user(conn, provider, subject)
        if existing is None:
            raise
        return existing


def count_demo_users(conn: sqlite3.Connection) -> int:
    """Visitors only: the invented customers (subject 'visitor:cN') are not counted."""
    return conn.execute("SELECT COUNT(*) FROM users WHERE provider = 'demo' AND subject NOT LIKE '%:%'").fetchone()[0]


def demo_family(conn: sqlite3.Connection, user_id: int) -> list:
    """A demo visitor and the invented customers made for them: the people whose tickets their desk shows."""
    row = conn.execute("SELECT subject FROM users WHERE id = ? AND provider = 'demo'", (user_id,)).fetchone()
    if row is None:
        return [user_id]
    base = row["subject"].split(":")[0]
    return [r["id"] for r in conn.execute(
        "SELECT id FROM users WHERE provider = 'demo' AND (subject = ? OR subject LIKE ?)", (base, base + ":%"))]


def old_demo_users(conn: sqlite3.Connection, hours: int) -> list:
    """Visitors older than `hours`, with the invented customers made for them."""
    visitors = conn.execute(
        "SELECT subject FROM users WHERE provider = 'demo' AND subject NOT LIKE '%:%' AND created_at < datetime('now', ?)",
        (f"-{int(hours)} hours",)).fetchall()
    ids = []
    for row in visitors:
        ids += [r["id"] for r in conn.execute(
            "SELECT id FROM users WHERE provider = 'demo' AND (subject = ? OR subject LIKE ?)", (row["subject"], row["subject"] + ":%"))]
    return ids


def delete_old_demo_users(conn: sqlite3.Connection, hours: int) -> int:
    """Remove demo accounts (and their invented data) that are older than `hours`. Returns how many visitors."""
    old = old_demo_users(conn, hours)
    for user_id in old:
        delete_user(conn, user_id)
    return len(old)


def delete_user(conn: sqlite3.Connection, user_id: int) -> dict:
    """Delete the account and everything in it."""
    removed = delete_all_user_data(conn, user_id)
    conn.execute("DELETE FROM outlook_links WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM rotations WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM report_attachments WHERE report_id IN (SELECT id FROM reports WHERE user_id = ?)", (user_id,))
    conn.execute("DELETE FROM report_messages WHERE report_id IN (SELECT id FROM reports WHERE user_id = ?)", (user_id,))
    conn.execute("DELETE FROM reports WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    conn.commit()
    return removed


# --- reports to support -----------------------------------------------------------
# status: "received" (saved, maybe not yet checked by SupportGuard) -> "answered" (the owner replied).


def add_report(conn: sqlite3.Connection, user_id: int, subject: str, body: str, created_at: str) -> int:
    cur = conn.execute(
        "INSERT INTO reports (user_id, subject, body, created_at) VALUES (?, ?, ?, ?)",
        (user_id, subject, body, created_at),
    )
    conn.commit()
    return cur.lastrowid


def count_reports_since(conn: sqlite3.Connection, user_id: int, since: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM reports WHERE user_id = ? AND created_at >= ?", (user_id, since)
    ).fetchone()[0]


def _report_row(row) -> dict:
    return dict(row) if row is not None else None


def get_report(conn: sqlite3.Connection, report_id: int, user_id: Optional[int] = None) -> Optional[dict]:
    """One report. With user_id, only if it belongs to that person."""
    if user_id is None:
        row = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
    else:
        row = conn.execute("SELECT * FROM reports WHERE id = ? AND user_id = ?", (report_id, user_id)).fetchone()
    return _report_row(row)


def list_reports(conn: sqlite3.Connection, user_id: Optional[int] = None) -> list:
    """Newest first. Without user_id: every report (the owner's inbox)."""
    if user_id is None:
        rows = conn.execute("SELECT * FROM reports ORDER BY id DESC").fetchall()
    else:
        rows = conn.execute("SELECT * FROM reports WHERE user_id = ? ORDER BY id DESC", (user_id,)).fetchall()
    return [dict(row) for row in rows]


def list_reports_of(conn: sqlite3.Connection, user_ids: list) -> list:
    marks = ",".join("?" * len(user_ids))
    return [dict(r) for r in conn.execute(f"SELECT * FROM reports WHERE user_id IN ({marks}) ORDER BY id DESC", user_ids)]


def get_report_of(conn: sqlite3.Connection, report_id: int, user_ids: list) -> Optional[dict]:
    marks = ",".join("?" * len(user_ids))
    row = conn.execute(f"SELECT * FROM reports WHERE id = ? AND user_id IN ({marks})", [report_id, *user_ids]).fetchone()
    return _report_row(row)


def save_report_triage(conn: sqlite3.Connection, report_id: int, ticket_id: Optional[str], case_json: str) -> None:
    conn.execute(
        "UPDATE reports SET ticket_id = ?, case_json = ?, send_error = NULL WHERE id = ?",
        (ticket_id, case_json, report_id),
    )
    conn.commit()


def save_report_error(conn: sqlite3.Connection, report_id: int, message: str) -> None:
    conn.execute("UPDATE reports SET send_error = ? WHERE id = ?", (message[:300], report_id))
    conn.commit()


def add_report_message(conn: sqlite3.Connection, report_id: int, author: str, text: str, created_at: str) -> int:
    """A line in the conversation. author is "user" or "owner"."""
    cur = conn.execute(
        "INSERT INTO report_messages (report_id, author, text, created_at) VALUES (?, ?, ?, ?)",
        (report_id, author, text, created_at),
    )
    if author == "owner":
        conn.execute("UPDATE reports SET reply = ?, replied_at = ?, status = 'answered' WHERE id = ?", (text, created_at, report_id))
    else:
        conn.execute("UPDATE reports SET status = 'received', closed_at = NULL WHERE id = ?", (report_id,))
    conn.commit()
    return cur.lastrowid


def list_report_messages(conn: sqlite3.Connection, report_id: int) -> list:
    rows = conn.execute(
        "SELECT id, author, text, created_at FROM report_messages WHERE report_id = ? ORDER BY id", (report_id,)
    ).fetchall()
    return [dict(row) for row in rows]


def add_attachment(conn: sqlite3.Connection, report_id: int, message_id, mime: str, data: bytes, created_at: str) -> int:
    cur = conn.execute(
        "INSERT INTO report_attachments (report_id, message_id, mime, data, created_at) VALUES (?, ?, ?, ?, ?)",
        (report_id, message_id, mime, data, created_at),
    )
    conn.commit()
    return cur.lastrowid


def list_attachments(conn: sqlite3.Connection, report_id: int) -> list:
    """Id, message and type only: the image itself is read with get_attachment."""
    rows = conn.execute(
        "SELECT id, message_id, mime FROM report_attachments WHERE report_id = ? ORDER BY id", (report_id,)
    ).fetchall()
    return [dict(row) for row in rows]


def get_attachment(conn: sqlite3.Connection, attachment_id: int) -> Optional[dict]:
    """The image and the report it belongs to (so the caller can check who may see it)."""
    row = conn.execute(
        "SELECT a.id, a.mime, a.data, a.report_id, r.user_id FROM report_attachments a "
        "JOIN reports r ON r.id = a.report_id WHERE a.id = ?", (attachment_id,)
    ).fetchone()
    return dict(row) if row else None


def set_report_closed(conn: sqlite3.Connection, report_id: int, closed_at: Optional[str]) -> None:
    conn.execute("UPDATE reports SET closed_at = ? WHERE id = ?", (closed_at, report_id))
    conn.commit()


def delete_report(conn: sqlite3.Connection, report_id: int) -> None:
    conn.execute("DELETE FROM report_attachments WHERE report_id = ?", (report_id,))
    conn.execute("DELETE FROM report_messages WHERE report_id = ?", (report_id,))
    conn.execute("DELETE FROM reports WHERE id = ?", (report_id,))
    conn.commit()


def count_user_messages_since(conn: sqlite3.Connection, user_id: int, since: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM report_messages m JOIN reports r ON r.id = m.report_id "
        "WHERE r.user_id = ? AND m.author = 'user' AND m.created_at >= ?", (user_id, since)
    ).fetchone()[0]


def first_user_id(conn: sqlite3.Connection) -> Optional[int]:
    row = conn.execute("SELECT MIN(id) FROM users").fetchone()
    return row[0]


# --- everything ----------------------------------------------------------------


def delete_all_user_data(conn: sqlite3.Connection, user_id: int) -> dict:
    """Remove everything the user entered. Returns how many of each."""
    series_ids = [row["id"] for row in conn.execute("SELECT id FROM event_series WHERE user_id = ?", (user_id,))]
    for series_id in series_ids:
        conn.execute("DELETE FROM event_skips WHERE series_id = ?", (series_id,))
    series = conn.execute("DELETE FROM event_series WHERE user_id = ?", (user_id,)).rowcount
    changes = conn.execute("DELETE FROM day_exceptions WHERE user_id = ?", (user_id,)).rowcount
    events = conn.execute("DELETE FROM events WHERE user_id = ?", (user_id,)).rowcount
    conn.commit()
    return {"day_changes": changes, "events": events, "series": series}


# --- Outlook connection ----------------------------------------------------------


def save_outlook_link(conn: sqlite3.Connection, user_id: int, locked_refresh_token: str) -> None:
    conn.execute(
        "INSERT INTO outlook_links (user_id, refresh_token, state, last_sync) VALUES (?, ?, 'ok', NULL)"
        " ON CONFLICT(user_id) DO UPDATE SET refresh_token = excluded.refresh_token, state = 'ok',"
        " connected_at = CURRENT_TIMESTAMP, last_sync = NULL",
        (user_id, locked_refresh_token),
    )
    conn.commit()


def get_outlook_link(conn: sqlite3.Connection, user_id: int) -> Optional[dict]:
    row = conn.execute(
        "SELECT refresh_token, state, connected_at, last_sync FROM outlook_links WHERE user_id = ?", (user_id,)
    ).fetchone()
    return dict(row) if row else None


def update_outlook_link(
    conn: sqlite3.Connection, user_id: int, *, state: Optional[str] = None,
    last_sync: Optional[str] = None, refresh_token: Optional[str] = None,
) -> None:
    for column, value in (("state", state), ("last_sync", last_sync), ("refresh_token", refresh_token)):
        if value is not None:
            conn.execute(f"UPDATE outlook_links SET {column} = ? WHERE user_id = ?", (value, user_id))
    conn.commit()


def delete_outlook_link(conn: sqlite3.Connection, user_id: int) -> int:
    """Forget the connection and remove every Outlook item. Returns how many items were removed."""
    removed = conn.execute("DELETE FROM events WHERE user_id = ? AND source = 'outlook'", (user_id,)).rowcount
    conn.execute("DELETE FROM outlook_links WHERE user_id = ?", (user_id,))
    conn.commit()
    return removed


def replace_outlook_events(conn: sqlite3.Connection, user_id: int, events: list, first: date, last: date) -> None:
    """Swap the Outlook items between two days for a fresh list (one transaction). Other items are untouched."""
    try:
        conn.execute(
            "DELETE FROM events WHERE user_id = ? AND source = 'outlook' AND day >= ? AND day <= ?",
            (user_id, first.isoformat(), last.isoformat()),
        )
        for event in events:
            conn.execute(
                "INSERT INTO events (user_id, day, kind, title, start, end, needs_office, optional, source)"
                " VALUES (?, ?, ?, ?, ?, ?, 0, 0, 'outlook')",
                (user_id, event.day.isoformat(), event.kind, event.title, event.start.isoformat(), event.end.isoformat()),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def event_source(conn: sqlite3.Connection, event_id: int, user_id: int) -> Optional[str]:
    row = conn.execute("SELECT source FROM events WHERE id = ? AND user_id = ?", (event_id, user_id)).fetchone()
    return row["source"] if row else None


# --- a person's own rotation (none saved = the default one) ---------------------


def get_user_rotation(conn: sqlite3.Connection, user_id: int) -> Optional[dict]:
    row = conn.execute("SELECT config FROM rotations WHERE user_id = ?", (user_id,)).fetchone()
    return json.loads(row["config"]) if row else None


def set_user_rotation(conn: sqlite3.Connection, user_id: int, config: dict) -> None:
    conn.execute(
        "INSERT INTO rotations (user_id, config, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
        "ON CONFLICT(user_id) DO UPDATE SET config = excluded.config, updated_at = CURRENT_TIMESTAMP",
        (user_id, json.dumps(config)),
    )
    conn.commit()


def reset_user_rotation(conn: sqlite3.Connection, user_id: int) -> bool:
    removed = conn.execute("DELETE FROM rotations WHERE user_id = ?", (user_id,)).rowcount
    conn.commit()
    return bool(removed)
