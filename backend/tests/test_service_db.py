from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from orbitly import db
from orbitly.config import DEFAULT_ROTATION as ROT
from orbitly.rotation import next_shift
from orbitly.service import describe_next, exception_from_payload, exception_to_dict

AMS = ZoneInfo("Europe/Amsterdam")


def test_leave_needs_a_reason():
    with pytest.raises(ValueError, match="reason"):
        exception_from_payload({"day": "2026-12-14", "kind": "leave"}, ROT)


def test_other_leave_needs_a_label():
    with pytest.raises(ValueError, match="label"):
        exception_from_payload({"day": "2026-12-14", "kind": "leave", "reason": "other"}, ROT)
    exc = exception_from_payload(
        {"day": "2026-12-14", "kind": "leave", "reason": "other", "label": "Moving day"}, ROT
    )
    assert exc.label == "Moving day"


def test_extra_needs_a_preset_or_both_times():
    with pytest.raises(ValueError):
        exception_from_payload({"day": "2026-12-19", "kind": "extra"}, ROT)
    with pytest.raises(ValueError):
        exception_from_payload({"day": "2026-12-19", "kind": "extra", "start": "14:00"}, ROT)
    ok = exception_from_payload({"day": "2026-12-19", "kind": "extra", "preset": "night"}, ROT)
    assert ok.shift_kind == "night"


def test_bad_inputs_get_plain_messages():
    with pytest.raises(ValueError, match="2026-12-14"):
        exception_from_payload({"day": "14/12/2026", "kind": "cancel"}, ROT)
    with pytest.raises(ValueError, match="08:30"):
        exception_from_payload({"day": "2026-12-19", "kind": "extra", "start": "8h", "end": "9"}, ROT)
    with pytest.raises(ValueError, match="kind"):
        exception_from_payload({"day": "2026-12-19", "kind": "party"}, ROT)


def test_database_round_trip_and_undo(tmp_path):
    conn = db.connect(str(tmp_path / "t.db"))
    exc = exception_from_payload({"day": "2026-12-19", "kind": "extra", "start": "14:00", "end": "18:00"}, ROT)
    saved = db.add_exception(conn, exc)
    assert saved.id == 1
    [loaded] = db.list_exceptions(conn)
    assert exception_to_dict(loaded)["start"] == "14:00"
    assert db.list_exceptions(conn, start=date(2026, 12, 20)) == []
    assert db.delete_exception(conn, saved.id) is True
    assert db.delete_exception(conn, saved.id) is False
    assert db.list_exceptions(conn) == []


def test_describe_next_in_progress_and_upcoming():
    now = datetime(2026, 12, 9, 0, 19, tzinfo=AMS)
    shift, in_progress = next_shift(ROT, [], now)
    info = describe_next(shift, in_progress, now)
    assert info["in_progress"] is True
    assert info["ends_in_minutes"] == 6 * 60 + 41
    assert "ends in 6 h 41 min" in info["summary"]

    later = datetime(2026, 12, 12, 12, 0, tzinfo=AMS)  # Saturday noon
    shift, in_progress = next_shift(ROT, [], later)
    info = describe_next(shift, in_progress, later)
    assert info["in_progress"] is False
    assert info["summary"].startswith("Normal shift starts Mon 14 Dec 08:00")
    assert info["starts_in_minutes"] == 1 * 24 * 60 + 20 * 60
