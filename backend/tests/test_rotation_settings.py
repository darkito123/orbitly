"""Your own rotation: validation, saving per person, and the web layer (the web part skips without FastAPI)."""

from datetime import date, timedelta

import pytest

from orbitly import db as real_db
from orbitly.config import DEFAULT_ROTATION
from orbitly.rotation import build_timeline
from orbitly.service import rotation_from_payload, rotation_to_dict

GOOD = {
    "anchor_monday": "2026-12-07",
    "week_pattern": ["night", "normal", "off"],
    "workdays": [0, 1, 2, 3, 4],
    "templates": {"normal": {"start": "08:00", "end": "16:30"}, "night": {"start": "22:30", "end": "07:00"}},
}


def bad(**changes):
    payload = {**GOOD, **changes}
    with pytest.raises(ValueError):
        rotation_from_payload(payload, DEFAULT_ROTATION)


def test_a_good_rotation_is_built_and_keeps_the_time_zone():
    rotation = rotation_from_payload(GOOD, DEFAULT_ROTATION)
    assert rotation.week_pattern == ("night", "normal", "off")
    assert rotation.timezone == DEFAULT_ROTATION.timezone
    assert rotation_to_dict(rotation)["templates"]["night"] == {"start": "22:30", "end": "07:00"}


def test_round_trip_through_the_dictionary_form():
    rotation = rotation_from_payload(GOOD, DEFAULT_ROTATION)
    again = rotation_from_payload(rotation_to_dict(rotation), DEFAULT_ROTATION)
    assert again == rotation


@pytest.mark.parametrize("changes", [
    {"week_pattern": []},
    {"week_pattern": ["off", "off"]},
    {"week_pattern": ["normal", "holiday"]},
    {"week_pattern": ["normal"] * 13},
    {"anchor_monday": "2026-12-08"},          # a Tuesday
    {"anchor_monday": "soon"},
    {"anchor_monday": None},
    {"workdays": []},
    {"workdays": [0, 7]},
    {"workdays": [True]},
    {"workdays": "mon"},
    {"templates": None},
    {"templates": {"normal": {"start": "08:00", "end": "16:30"}}},
    {"templates": {"normal": {"start": "08:00", "end": "08:00"}, "night": {"start": "22:30", "end": "07:00"}}},
    {"templates": {"normal": {"start": "8am", "end": "16:30"}, "night": {"start": "22:30", "end": "07:00"}}},
])
def test_bad_input_is_refused_in_plain_words(changes):
    bad(**changes)


def test_workdays_are_sorted_and_deduplicated():
    rotation = rotation_from_payload({**GOOD, "workdays": [4, 0, 0, 2]}, DEFAULT_ROTATION)
    assert rotation.workdays == (0, 2, 4)


def test_off_weeks_have_no_shifts_and_the_pattern_repeats():
    rotation = rotation_from_payload(GOOD, DEFAULT_ROTATION)
    first = date(2026, 12, 7)
    timeline = build_timeline(rotation, [], first, first + timedelta(days=20))
    days = {s.day for s in timeline.shifts}
    assert first in days and first + timedelta(days=7) in days       # night week, normal week
    assert first + timedelta(days=14) not in days                    # the off week


def test_nothing_saved_means_nothing_stored(tmp_path):
    conn = real_db.connect(str(tmp_path / "r.db"))
    user = real_db.create_user(conn, "google", "a")
    assert real_db.get_user_rotation(conn, user) is None


def test_each_person_has_their_own_rotation(tmp_path):
    conn = real_db.connect(str(tmp_path / "r.db"))
    one = real_db.create_user(conn, "google", "a")
    two = real_db.create_user(conn, "google", "b")
    real_db.set_user_rotation(conn, one, rotation_to_dict(rotation_from_payload(GOOD, DEFAULT_ROTATION)))
    assert real_db.get_user_rotation(conn, one)["week_pattern"] == ["night", "normal", "off"]
    assert real_db.get_user_rotation(conn, two) is None
    real_db.set_user_rotation(conn, one, {**GOOD, "week_pattern": ["normal"]})        # saving again replaces it
    assert real_db.get_user_rotation(conn, one)["week_pattern"] == ["normal"]
    assert real_db.reset_user_rotation(conn, one) is True
    assert real_db.get_user_rotation(conn, one) is None
    assert real_db.reset_user_rotation(conn, one) is False


def test_deleting_the_account_deletes_the_rotation(tmp_path):
    conn = real_db.connect(str(tmp_path / "r.db"))
    user = real_db.create_user(conn, "google", "a")
    real_db.set_user_rotation(conn, user, GOOD)
    real_db.delete_user(conn, user)
    assert conn.execute("SELECT COUNT(*) FROM rotations").fetchone()[0] == 0


def test_deleting_your_data_keeps_the_rotation(tmp_path):
    conn = real_db.connect(str(tmp_path / "r.db"))
    user = real_db.create_user(conn, "google", "a")
    real_db.set_user_rotation(conn, user, GOOD)
    real_db.delete_all_user_data(conn, user)
    assert real_db.get_user_rotation(conn, user) is not None
