import csv
import io
import sqlite3
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from orbitly import db
from orbitly.config import DEFAULT_ROTATION as ROT
from orbitly.events import (
    Repeat,
    event_from_payload,
    event_to_dict,
    expand_series,
    find_clashes,
    series_from_event,
    series_from_payload,
)
from orbitly.export import to_csv
from orbitly.rotation import build_timeline

AMS = ZoneInfo("Europe/Amsterdam")


def tuesday(**over):
    base = {
        "kind": "meeting", "day": "2026-12-15", "title": "Shop floor", "start": "15:00", "end": "15:15",
        "needs_office": True, "repeat": {"every_weeks": 1, "until": "2027-03-31"},
    }
    base.update(over)
    return base


def make_series(**over):
    series = series_from_event(event_from_payload(tuesday(**over), ROT))
    series.id = 7
    return series


def days(events):
    return [e.day for e in events]


# --- reading the repeat rule -------------------------------------------------


def test_repeat_until_a_date_is_read():
    event = event_from_payload(tuesday(), ROT)
    assert event.repeat == Repeat(1, date(2027, 3, 31), None)


def test_repeat_a_number_of_times_is_read():
    event = event_from_payload(tuesday(repeat={"every_weeks": 2, "count": 5}), ROT)
    assert event.repeat == Repeat(2, None, 5)


@pytest.mark.parametrize("repeat, message", [
    ({"every_weeks": 1}, "when it stops"),
    ({"every_weeks": 1, "count": 5, "until": "2027-01-31"}, "not both"),
    ({"every_weeks": 5, "count": 5}, "1 to 4 weeks"),
    ({"every_weeks": 1, "count": 1}, "between 2 and"),
    ({"every_weeks": 1, "count": 500}, "between 2 and"),
    ({"every_weeks": 1, "count": "ten"}, "between 2 and"),
    ({"every_weeks": 1, "until": "2026-12-01"}, "before the first day"),
    ({"every_weeks": 1, "until": "2031-01-01"}, "at most 3 years"),
    ({"every_weeks": 1, "until": "soon"}, "2026-12-14"),
    ("weekly", "how often"),
])
def test_bad_repeat_rules_get_plain_messages(repeat, message):
    with pytest.raises(ValueError, match=message):
        event_from_payload(tuesday(repeat=repeat), ROT)


# --- expanding a series ------------------------------------------------------


def test_tuesday_meeting_until_31_march_has_16_occurrences():
    series = make_series()
    events = expand_series(series, set(), date(2026, 12, 1), date(2027, 6, 30), AMS)
    assert len(events) == 16
    assert events[0].day == date(2026, 12, 15) and events[-1].day == date(2027, 3, 30)
    assert {d.weekday() for d in days(events)} == {1}  # always Tuesday
    assert all(e.start.hour == 15 and e.end.minute == 15 for e in events)


def test_thursday_optional_meeting_has_15_occurrences():
    series = make_series(day="2026-12-17", needs_office=False, optional=True)
    events = expand_series(series, set(), date(2026, 12, 1), date(2027, 6, 30), AMS)
    assert len(events) == 15 and all(e.optional and not e.needs_office for e in events)


def test_count_includes_the_first_occurrence():
    series = make_series(repeat={"every_weeks": 1, "count": 5})
    events = expand_series(series, set(), date(2026, 12, 1), date(2027, 12, 31), AMS)
    assert days(events) == [date(2026, 12, 15), date(2026, 12, 22), date(2026, 12, 29), date(2027, 1, 5), date(2027, 1, 12)]


def test_every_two_weeks():
    series = make_series(repeat={"every_weeks": 2, "count": 3})
    events = expand_series(series, set(), date(2026, 12, 1), date(2027, 12, 31), AMS)
    assert days(events) == [date(2026, 12, 15), date(2026, 12, 29), date(2027, 1, 12)]


def test_window_in_the_middle_of_a_series_only_returns_that_window():
    series = make_series()
    events = expand_series(series, set(), date(2027, 1, 20), date(2027, 2, 10), AMS)
    assert days(events) == [date(2027, 1, 26), date(2027, 2, 2), date(2027, 2, 9)]


def test_window_before_the_series_starts_is_empty():
    assert expand_series(make_series(), set(), date(2026, 11, 1), date(2026, 12, 14), AMS) == []


def test_removed_occurrences_are_skipped_but_still_count():
    series = make_series(repeat={"every_weeks": 1, "count": 3})
    events = expand_series(series, {date(2026, 12, 22)}, date(2026, 12, 1), date(2027, 3, 1), AMS)
    assert days(events) == [date(2026, 12, 15), date(2026, 12, 29)]  # still only 3 slots


def test_occurrences_have_unique_keys_and_know_their_series():
    events = expand_series(make_series(), set(), date(2026, 12, 1), date(2027, 1, 31), AMS)
    assert len({e.key for e in events}) == len(events)
    assert events[0].key == "s7:2026-12-15" and events[0].series_id == 7
    assert event_to_dict(events[0])["repeat"]["text"] == "Every week, until 31 Mar 2027"


def test_wall_clock_time_survives_the_clock_change():
    # 28 March 2027 is when clocks go forward; the Tuesday meeting stays at 15:00 local time
    events = expand_series(make_series(), set(), date(2027, 3, 23), date(2027, 3, 30), AMS)
    assert [e.start.hour for e in events] == [15, 15]
    assert events[0].start.utcoffset() != events[1].start.utcoffset()


# --- clashes with the real rotation ------------------------------------------


def test_tuesday_meeting_is_flagged_only_on_night_week_tuesdays():
    series = make_series()
    events = expand_series(series, set(), date(2026, 12, 15), date(2027, 3, 30), AMS)
    shifts = build_timeline(ROT, [], date(2026, 12, 14), date(2027, 3, 30)).shifts
    clashes = find_clashes(events, shifts)
    flagged = [e.day for e in events if clashes[e.key]]
    # night weeks start 25 Jan and 15 Mar, so their Tuesdays are 26 Jan and 16 Mar
    assert flagged == [date(2027, 1, 26), date(2027, 3, 16)]


# --- editing and storage -----------------------------------------------------


def test_editing_a_series_keeps_the_first_day_and_checks_the_rule():
    changed = series_from_payload(
        {"kind": "meeting", "title": "Shop floor weekly", "start": "15:30", "end": "15:45",
         "needs_office": False, "optional": True, "repeat": {"every_weeks": 2, "count": 4}},
        date(2026, 12, 15),
    )
    assert changed.start_day == date(2026, 12, 15) and changed.every_weeks == 2 and changed.optional
    with pytest.raises(ValueError, match="when it stops"):
        series_from_payload({"kind": "meeting", "start": "15:30", "end": "15:45", "repeat": {"every_weeks": 1}}, date(2026, 12, 15))
    with pytest.raises(ValueError, match="before the first day"):
        series_from_payload({"kind": "meeting", "start": "15:30", "end": "15:45",
                             "repeat": {"every_weeks": 1, "until": "2026-12-01"}}, date(2026, 12, 15))


def test_series_database_round_trip_skips_edit_and_delete(tmp_path):
    conn = db.connect(str(tmp_path / "s.db"))
    saved = db.add_series(conn, make_series())
    assert db.get_series(conn, saved.id).title == "Shop floor"
    assert [s.id for s in db.list_series(conn, until=date(2026, 12, 14))] == []
    assert [s.id for s in db.list_series(conn, until=date(2026, 12, 15))] == [saved.id]

    db.add_skip(conn, saved.id, date(2026, 12, 22))
    db.add_skip(conn, saved.id, date(2026, 12, 22))  # twice is harmless
    assert db.list_skips(conn, [saved.id]) == {saved.id: {date(2026, 12, 22)}}
    assert db.remove_skip(conn, saved.id, date(2026, 12, 22)) is True
    assert db.remove_skip(conn, saved.id, date(2026, 12, 22)) is False

    edited = make_series(title="Renamed", optional=True)
    assert db.update_series(conn, saved.id, edited) is True
    assert db.get_series(conn, saved.id).title == "Renamed" and db.get_series(conn, saved.id).optional

    db.add_skip(conn, saved.id, date(2026, 12, 29))
    assert db.delete_series(conn, saved.id) is True
    assert db.delete_series(conn, saved.id) is False
    assert conn.execute("SELECT COUNT(*) FROM event_skips").fetchone()[0] == 0


def test_editing_a_one_off_event_and_a_day_change(tmp_path):
    conn = db.connect(str(tmp_path / "u.db"))
    event = db.add_event(conn, event_from_payload({"kind": "life", "day": "2026-12-16", "title": "Delivery", "start": "13:00", "end": "17:00"}, ROT))
    changed = event_from_payload({"kind": "life", "day": "2026-12-17", "title": "Delivery moved", "start": "09:00", "end": "11:00"}, ROT)
    assert db.update_event(conn, event.id, changed) is True
    [loaded] = db.list_events(conn)
    assert loaded.title == "Delivery moved" and loaded.day == date(2026, 12, 17)
    assert db.update_event(conn, 999, changed) is False


def test_old_database_without_the_optional_column_is_upgraded(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL DEFAULT 1,
            day TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
            needs_office INTEGER NOT NULL DEFAULT 0, source TEXT NOT NULL DEFAULT 'manual',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        INSERT INTO events (day, kind, title, start, end) VALUES
            ('2026-12-16', 'meeting', 'Old meeting', '2026-12-16T14:00:00+01:00', '2026-12-16T15:00:00+01:00');
    """)
    old.commit()
    old.close()
    conn = db.connect(path)
    [loaded] = db.list_events(conn)
    assert loaded.title == "Old meeting" and loaded.optional is False


def test_delete_all_removes_series_and_skips_too(tmp_path):
    conn = db.connect(str(tmp_path / "a.db"))
    saved = db.add_series(conn, make_series())
    db.add_skip(conn, saved.id, date(2026, 12, 22))
    assert db.delete_all_user_data(conn) == {"day_changes": 0, "events": 0, "series": 1}
    assert db.list_series(conn) == [] and conn.execute("SELECT COUNT(*) FROM event_skips").fetchone()[0] == 0


def test_csv_marks_repeating_optional_and_office_meetings():
    events = expand_series(make_series(day="2026-12-17", needs_office=False, optional=True,
                                       repeat={"every_weeks": 1, "count": 2}), set(), date(2026, 12, 1), date(2027, 1, 31), AMS)
    rows = list(csv.reader(io.StringIO(to_csv([], [], events))))
    assert rows[1][4] == "optional, repeating"
