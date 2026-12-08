from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from orbitly.config import DEFAULT_ROTATION as ROT
from orbitly.rotation import (
    DayException,
    Rotation,
    ShiftTemplate,
    build_timeline,
    next_shift,
)

AMS = ZoneInfo("Europe/Amsterdam")


def local(y, m, d, hh=0, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=AMS)


def shifts_for(start, end, exceptions=()):
    return build_timeline(ROT, list(exceptions), start, end).shifts


# --- the rotation itself -----------------------------------------------------


def test_anchor_week_is_the_night_week():
    shifts = shifts_for(date(2026, 12, 7), date(2026, 12, 11))
    assert [s.kind for s in shifts] == ["night"] * 5
    monday = shifts[0]
    assert monday.start == local(2026, 12, 7, 22, 30)
    assert monday.end == local(2026, 12, 8, 7, 0)


def test_friday_night_ends_saturday_morning():
    friday = shifts_for(date(2026, 12, 11), date(2026, 12, 11))[0]
    assert friday.start == local(2026, 12, 11, 22, 30)
    assert friday.end == local(2026, 12, 12, 7, 0)


def test_six_normal_weeks_follow_the_night_week():
    for monday in [date(2026, 12, 14), date(2026, 12, 21), date(2026, 12, 28),
                   date(2027, 1, 4), date(2027, 1, 11), date(2027, 1, 18)]:
        shifts = shifts_for(monday, monday + timedelta(days=4))
        assert [s.kind for s in shifts] == ["normal"] * 5, monday
    first = shifts_for(date(2026, 12, 14), date(2026, 12, 14))[0]
    assert first.start == local(2026, 12, 14, 8, 0)
    assert first.end == local(2026, 12, 14, 16, 30)


def test_next_night_weeks_are_25_jan_and_15_mar_2027():
    for monday in (date(2027, 1, 25), date(2027, 3, 15)):
        shifts = shifts_for(monday, monday + timedelta(days=4))
        assert [s.kind for s in shifts] == ["night"] * 5, monday
    # and the weeks right before are normal
    assert shifts_for(date(2027, 1, 18), date(2027, 1, 18))[0].kind == "normal"
    assert shifts_for(date(2027, 3, 8), date(2027, 3, 8))[0].kind == "normal"


def test_cycle_works_backwards_before_the_anchor():
    # 49 days before 7 Dec 2026 is 19 Oct 2026: also a night week
    assert shifts_for(date(2026, 10, 19), date(2026, 10, 19))[0].kind == "night"
    assert shifts_for(date(2026, 10, 26), date(2026, 10, 26))[0].kind == "normal"


def test_no_weekend_shifts_in_the_rotation():
    shifts = shifts_for(date(2026, 12, 12), date(2026, 12, 13))  # Sat, Sun
    assert shifts == []


# --- clock changes (not Joseph's pattern, but must be right for other people) -


def test_night_shift_across_spring_clock_change_is_shorter():
    rot = Rotation(
        anchor_monday=date(2027, 3, 22),
        week_pattern=("night",),
        templates={"night": ShiftTemplate("night", time(22, 30), time(7, 0))},
        workdays=(5,),  # Saturdays only
    )
    shift = build_timeline(rot, [], date(2027, 3, 27), date(2027, 3, 27)).shifts[0]
    assert shift.real_hours == 7.5  # normally 8.5, one hour is skipped


def test_night_shift_across_autumn_clock_change_is_longer():
    rot = Rotation(
        anchor_monday=date(2027, 10, 25),
        week_pattern=("night",),
        templates={"night": ShiftTemplate("night", time(22, 30), time(7, 0))},
        workdays=(5,),
    )
    shift = build_timeline(rot, [], date(2027, 10, 30), date(2027, 10, 30)).shifts[0]
    assert shift.real_hours == 9.5


def test_joseph_night_weeks_never_touch_a_clock_change():
    # every night week from now until end of 2028 has 8.5 real hours
    monday = date(2026, 12, 7)
    end = date(2028, 12, 31)
    while monday <= end:
        shifts = shifts_for(monday, monday + timedelta(days=4))
        for s in shifts:
            assert s.real_hours == 8.5, s
        monday += timedelta(days=49)


# --- day exceptions ----------------------------------------------------------


def test_leave_removes_the_shift_and_leaves_a_marker():
    exc = DayException(day=date(2026, 12, 14), kind="leave", reason="vacation")
    tl = build_timeline(ROT, [exc], date(2026, 12, 14), date(2026, 12, 15))
    assert [s.day for s in tl.shifts] == [date(2026, 12, 15)]
    assert tl.markers[0].marker == "leave" and tl.markers[0].reason == "vacation"


def test_public_holiday_label_keeps_the_shift():
    exc = DayException(day=date(2026, 12, 25), kind="label", label="Public holiday")
    tl = build_timeline(ROT, [exc], date(2026, 12, 25), date(2026, 12, 25))
    assert len(tl.shifts) == 1  # 25 Dec 2026 is a Friday, worked
    assert tl.markers[0].label == "Public holiday"


def test_cancel_removes_the_shift():
    exc = DayException(day=date(2026, 12, 15), kind="cancel")
    assert shifts_for(date(2026, 12, 15), date(2026, 12, 15), [exc]) == []


def test_extra_shift_with_preset_adds_a_shift_on_a_free_day():
    exc = DayException(day=date(2026, 12, 19), kind="extra", shift_kind="normal")  # Saturday
    shifts = shifts_for(date(2026, 12, 19), date(2026, 12, 19), [exc])
    assert len(shifts) == 1
    assert shifts[0].source == "extra" and shifts[0].changed
    assert shifts[0].start == local(2026, 12, 19, 8, 0)


def test_extra_shift_with_custom_times():
    exc = DayException(day=date(2026, 12, 19), kind="extra", start=time(14, 0), end=time(18, 0))
    shift = shifts_for(date(2026, 12, 19), date(2026, 12, 19), [exc])[0]
    assert shift.kind == "custom" and shift.real_hours == 4


def test_swap_replaces_the_rotation_shift():
    exc = DayException(day=date(2026, 12, 16), kind="swap", shift_kind="night")
    shifts = shifts_for(date(2026, 12, 16), date(2026, 12, 16), [exc])
    assert len(shifts) == 1 and shifts[0].kind == "night" and shifts[0].changed


def test_exceptions_never_change_the_rotation_itself():
    exc = DayException(day=date(2026, 12, 14), kind="leave", reason="sick")
    shifts_for(date(2026, 12, 14), date(2026, 12, 18), [exc])
    assert shifts_for(date(2026, 12, 14), date(2026, 12, 14))[0].kind == "normal"


def test_extra_without_times_or_preset_is_rejected():
    exc = DayException(day=date(2026, 12, 19), kind="extra")
    with pytest.raises(ValueError):
        shifts_for(date(2026, 12, 19), date(2026, 12, 19), [exc])


# --- what is next ------------------------------------------------------------


def test_night_shift_in_progress_after_midnight():
    # Wed 9 Dec 2026, 00:19: the Tuesday night shift (22:30 -> 07:00) is running
    shift, in_progress = next_shift(ROT, [], local(2026, 12, 9, 0, 19))
    assert in_progress is True
    assert shift.day == date(2026, 12, 8)


def test_next_shift_after_a_night_shift_ended():
    shift, in_progress = next_shift(ROT, [], local(2026, 12, 9, 7, 30))
    assert in_progress is False
    assert shift.start == local(2026, 12, 9, 22, 30)


def test_next_shift_after_the_night_week_is_monday_morning():
    shift, in_progress = next_shift(ROT, [], local(2026, 12, 12, 7, 1))  # Saturday 07:01
    assert in_progress is False
    assert shift.start == local(2026, 12, 14, 8, 0)


def test_next_shift_skips_leave_days():
    exc = DayException(day=date(2026, 12, 14), kind="leave", reason="vacation")
    shift, _ = next_shift(ROT, [exc], local(2026, 12, 12, 12, 0))
    assert shift.start == local(2026, 12, 15, 8, 0)


def test_next_shift_needs_an_aware_datetime():
    with pytest.raises(ValueError):
        next_shift(ROT, [], datetime(2026, 12, 9, 0, 19))
