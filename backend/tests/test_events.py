import csv
import io
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from orbitly import db
from orbitly.config import DEFAULT_ROTATION as ROT
from orbitly.events import Event, event_from_payload, find_clashes, overlaps
from orbitly.export import to_csv
from orbitly.rotation import DayException, build_timeline

AMS = ZoneInfo("Europe/Amsterdam")


def payload(**over):
    base = {"kind": "meeting", "day": "2026-12-16", "title": "Team meeting", "start": "14:00", "end": "15:00"}
    base.update(over)
    return base


def make(id_, **over):
    event = event_from_payload(payload(**over), ROT)
    event.id = id_
    return event


# --- validation --------------------------------------------------------------


def test_meeting_without_title_gets_a_default():
    assert event_from_payload(payload(title=""), ROT).title == "Meeting"


def test_life_item_needs_a_title():
    with pytest.raises(ValueError, match="title"):
        event_from_payload(payload(kind="life", title=" "), ROT)


def test_end_must_be_after_start():
    with pytest.raises(ValueError, match="after the start"):
        event_from_payload(payload(start="15:00", end="15:00"), ROT)
    with pytest.raises(ValueError, match="after the start"):
        event_from_payload(payload(start="23:00", end="01:00"), ROT)


def test_times_and_day_are_required_and_checked():
    with pytest.raises(ValueError, match="start and an end"):
        event_from_payload(payload(end=None), ROT)
    with pytest.raises(ValueError, match="08:30"):
        event_from_payload(payload(start="2pm"), ROT)
    with pytest.raises(ValueError, match="2026-12-14"):
        event_from_payload(payload(day="tomorrow"), ROT)
    with pytest.raises(ValueError, match="kind"):
        event_from_payload(payload(kind="party"), ROT)


def test_title_length_is_limited():
    with pytest.raises(ValueError, match="80"):
        event_from_payload(payload(title="x" * 81), ROT)


def test_only_meetings_can_need_the_office():
    assert event_from_payload(payload(needs_office=True), ROT).needs_office is True
    assert event_from_payload(payload(kind="life", title="Delivery", needs_office=True), ROT).needs_office is False
    assert event_from_payload(payload(needs_office="yes"), ROT).needs_office is False


# --- clashes -----------------------------------------------------------------


def day_shifts(start, end, exceptions=()):
    return build_timeline(ROT, list(exceptions), start, end).shifts


def test_touching_ends_do_not_clash():
    a = make(1, start="10:00", end="11:00")
    b = make(2, start="11:00", end="12:00")
    assert overlaps(a.start, a.end, b.start, b.end) is False


def test_overlapping_events_clash_both_ways():
    a = make(1, start="14:00", end="15:00")  # meeting inside the shift: fine
    b = make(2, kind="life", title="Package delivery", start="14:30", end="16:00")
    result = find_clashes([a, b], day_shifts(date(2026, 12, 15), date(2026, 12, 16)))
    assert result["e1"] == [{"with": "event", "label": "Package delivery"}]
    assert result["e2"] == [
        {"with": "shift", "label": "Normal shift"},
        {"with": "event", "label": "Team meeting"},
    ]


def test_delivery_during_a_normal_shift_clashes_with_the_shift():
    # 16 Dec 2026 is a normal week: 08:00-16:30
    delivery = make(1, kind="life", title="Package delivery", day="2026-12-16", start="13:00", end="17:00")
    result = find_clashes([delivery], day_shifts(date(2026, 12, 15), date(2026, 12, 16)))
    assert result["e1"] == [{"with": "shift", "label": "Normal shift"}]


def test_early_morning_item_clashes_with_the_night_shift_that_started_yesterday():
    # Night week 7-11 Dec: Wednesday 9 Dec 05:00 is inside Tuesday's night shift
    early = make(1, kind="life", title="Phone call", day="2026-12-09", start="05:00", end="06:00")
    shifts = day_shifts(date(2026, 12, 8), date(2026, 12, 9))  # includes the day before
    assert find_clashes([early], shifts)["e1"] == [{"with": "shift", "label": "Night shift"}]
    # without the day before, the clash would be missed: this is why the API always includes it
    assert find_clashes([early], day_shifts(date(2026, 12, 9), date(2026, 12, 9)))["e1"] == []


def test_no_clash_on_a_free_day():
    saturday = make(1, kind="life", title="Haircut", day="2026-12-19", start="10:00", end="11:00")
    assert find_clashes([saturday], day_shifts(date(2026, 12, 18), date(2026, 12, 19)))["e1"] == []


def test_meeting_inside_a_shift_is_normal():
    meeting = make(1, day="2026-12-16", start="14:00", end="15:00")
    assert find_clashes([meeting], day_shifts(date(2026, 12, 15), date(2026, 12, 16)))["e1"] == []


def test_meeting_during_the_night_shift_is_normal_even_after_midnight():
    meeting = make(1, day="2026-12-09", start="03:00", end="04:00")  # Tuesday's night shift is running
    assert find_clashes([meeting], day_shifts(date(2026, 12, 8), date(2026, 12, 9)))["e1"] == []


def test_meeting_outside_the_shift_is_flagged():
    # night week: a 10:00 meeting on Wednesday is while sleeping
    morning = make(1, day="2026-12-09", start="10:00", end="11:00")
    assert find_clashes([morning], day_shifts(date(2026, 12, 8), date(2026, 12, 9)))["e1"] == [
        {"with": "off-shift", "label": "your shift hours"}]
    # and on a free day
    saturday = make(2, day="2026-12-19", start="10:00", end="11:00")
    assert find_clashes([saturday], day_shifts(date(2026, 12, 18), date(2026, 12, 19)))["e2"][0]["with"] == "off-shift"


def test_meeting_that_sticks_out_of_the_shift_is_flagged():
    late = make(1, day="2026-12-16", start="16:00", end="17:00")  # shift ends 16:30
    assert find_clashes([late], day_shifts(date(2026, 12, 15), date(2026, 12, 16)))["e1"][0]["with"] == "off-shift"


def test_leave_day_removes_the_shift_clash():
    leave = DayException(day=date(2026, 12, 16), kind="leave", reason="vacation")
    delivery = make(1, kind="life", title="Delivery", day="2026-12-16", start="13:00", end="17:00")
    shifts = day_shifts(date(2026, 12, 15), date(2026, 12, 16), [leave])
    assert find_clashes([delivery], shifts)["e1"] == []


# --- storage -----------------------------------------------------------------


def test_database_round_trip_and_delete(tmp_path):
    conn = db.connect(str(tmp_path / "e.db"))
    saved = db.add_event(conn, event_from_payload(payload(needs_office=True), ROT))
    assert saved.id == 1
    [loaded] = db.list_events(conn)
    assert loaded.title == "Team meeting" and loaded.needs_office is True
    assert loaded.start == datetime(2026, 12, 16, 14, 0, tzinfo=AMS)
    assert db.list_events(conn, start=date(2026, 12, 17)) == []
    assert db.delete_event(conn, saved.id) is True
    assert db.delete_event(conn, saved.id) is False


def test_delete_all_user_data(tmp_path):
    conn = db.connect(str(tmp_path / "d.db"))
    db.add_event(conn, event_from_payload(payload(), ROT))
    db.add_exception(conn, DayException(day=date(2026, 12, 14), kind="cancel"))
    assert db.delete_all_user_data(conn) == {"day_changes": 1, "events": 1, "series": 0}
    assert db.list_events(conn) == [] and db.list_exceptions(conn) == []


# --- export ------------------------------------------------------------------


def test_csv_has_shifts_changes_and_events_in_time_order():
    tl = build_timeline(ROT, [DayException(day=date(2026, 12, 15), kind="leave", reason="sick")],
                        date(2026, 12, 14), date(2026, 12, 15))
    text = to_csv(tl.shifts, tl.markers, [make(1, day="2026-12-14", start="18:00", end="19:00", needs_office=True)])
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0] == ["type", "title", "start", "end", "details"]
    assert [r[0] for r in rows[1:]] == ["shift", "meeting", "day change"]
    assert rows[2][4] == "in the office"
    assert rows[3][1] == "sick"


def test_csv_defuses_spreadsheet_formulas():
    evil = make(1, kind="life", title="=HYPERLINK(\"http://x\")", day="2026-12-19", start="10:00", end="11:00")
    text = to_csv([], [], [evil])
    assert list(csv.reader(io.StringIO(text)))[1][1].startswith("'=")
