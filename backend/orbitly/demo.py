"""Demo mode: a visitor tries Orbitly with invented data, never anyone's real data.

Switched on with ORBITLY_DEMO=1 (the demo should run with its own database, ORBITLY_DB=demo.db).
Each visitor gets their own throw-away account filled with made-up meetings and day changes around today,
and the account is removed after a day. In demo mode there is no Google or Microsoft sign-in, no Outlook,
no screenshots. The visitor plays the owner of a small support desk: invented customers' tickets, which
SupportGuard triages, and the visitor's own reports. Nothing real can be entered, read or sent.

The shifts themselves come from the rotation in config.py (a 7-week pattern), the same as in the real app.
"""

from __future__ import annotations

import secrets
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from . import db
from .events import Event, Series
from .rotation import DayException

DEMO_PROVIDER = "demo"
MAX_DEMO_ACCOUNTS = 200  # a busy demo says "try again later" instead of growing without limit
KEEP_HOURS = 24


def _at(day: date, hour: int, minute: int, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=tz)


def seed(conn, user_id: int, today: date, tz: ZoneInfo) -> None:
    """Fill one account with invented items around `today` (the Monday of this week is the anchor)."""
    monday = today - timedelta(days=today.weekday())

    def day(offset: int) -> date:
        return monday + timedelta(days=offset)

    # A weekly meeting in the office, and an optional one.
    db.add_series(conn, Series(kind="meeting", title="Team planning", start_day=day(1), start=time(10, 0), end=time(11, 0),
                               every_weeks=1, until=None, count=8, needs_office=True), user_id)
    db.add_series(conn, Series(kind="meeting", title="Open Q&A", start_day=day(3), start=time(14, 0), end=time(14, 45),
                               every_weeks=2, until=None, count=5, optional=True), user_id)

    # One-off items. The parcel window overlaps the planning meeting on purpose, so the clash warning shows.
    items = [
        ("life", "Parcel delivery", day(1), (10, 30), (12, 30), False, False),
        ("meeting", "Project review", day(2), (9, 0), (10, 0), False, False),
        ("life", "Dentist", day(4), (17, 0), (17, 45), False, False),
        ("meeting", "Quarterly all-hands", day(8), (13, 0), (14, 30), True, False),
    ]
    for kind, title, when, start, end, office, optional in items:
        db.add_event(conn, Event(day=when, kind=kind, title=title, start=_at(when, *start, tz), end=_at(when, *end, tz),
                                 needs_office=office, optional=optional, source="manual"), user_id)

    # Day changes: an office-day label, a holiday label, a leave day and an extra shift.
    changes = [
        DayException(day=day(2), kind="label", label="Office day"),
        DayException(day=day(11), kind="leave", reason="vacation"),
        DayException(day=day(5), kind="extra", shift_kind="normal"),
    ]
    for change in changes:
        db.add_exception(conn, change, user_id)


# Made-up customers and their tickets, so the support desk is full the moment the visitor opens it. Each customer is
# a separate throw-away account (so every ticket has its own anonymous number). The visitor plays the owner: they
# read these tickets, SupportGuard's case files and drafts, and answer them. Same kind of text people really write.
SAMPLE_TICKETS = (
    ("package delivery", "A courier is coming between 14:00 and 16:00 but I have a meeting. Can the app warn me about this?"),
    ("Outlook admin", "I tried connecting my work Outlook and microsoft says I need an administrator. can you give me access anyway"),
    ("night shift on wrong day?", "My night shift starts friday 22:30 but the app shows it on friday and the end on saturday. is that a bug?"),
    ("times are off", "I'm on holiday in Thailand and all the times in Orbitly are 6 hours off compared to my phone"),
    ("missing meeting", "A meeting I made in Outlook this morning is not in Orbitly"),
    ("everything is gone", "I logged in with Microsoft this time instead of Google and now everything I entered is gone"),
    ("share with my wife", "Can my wife see my shifts in her own app?"),
    ("everything vanished", "I pressed delete and lost all my meetings, I need them back urgently"),
    ("invoice", "I need an invoice for my subscription and I was charged twice"),
    ("recipe", "What is a good recipe for lasagna?"),
)


def expire(conn) -> list:
    """Remove demo accounts older than a day. Returns the ids of their tickets, so SupportGuard can forget them too."""
    users = db.old_demo_users(conn, KEEP_HOURS)
    ids = []
    if users:
        marks = ",".join("?" * len(users))
        ids = [row["id"] for row in conn.execute(f"SELECT id FROM reports WHERE user_id IN ({marks})", users)]
    db.delete_old_demo_users(conn, KEEP_HOURS)
    return ids


def add_sample_reports(conn, user_id: int, now_iso: str) -> list:
    """Make the invented customers and save their tickets for this visitor's desk. Returns the ticket ids (the caller
    sends them to SupportGuard)."""
    mine = conn.execute("SELECT subject FROM users WHERE id = ?", (user_id,)).fetchone()["subject"]
    ids = []
    for number, (subject, body) in enumerate(SAMPLE_TICKETS, 1):
        customer = db.create_user(conn, DEMO_PROVIDER, f"{mine}:c{number}")
        ids.append(db.add_report(conn, customer, subject, body, now_iso))
    return ids


def start_visit(conn, today: date, tz: ZoneInfo) -> int:
    """Make a new demo account for one visitor. Returns the user number, or 0 if the demo is full."""
    if db.count_demo_users(conn) >= MAX_DEMO_ACCOUNTS:
        return 0
    user = db.create_user(conn, DEMO_PROVIDER, secrets.token_urlsafe(16))
    seed(conn, user, today, tz)
    return user
