"""The rotation engine: turns a repeating pattern into real, dated shifts.

Plain-words summary
-------------------
* A *rotation* says: "starting from this Monday, weeks follow this pattern
  (for example 1 night week, then 6 normal weeks), and I work Monday to Friday".
* A *shift template* says when a kind of shift starts and ends
  (a night shift starts at 22:30 and ends at 07:00 the NEXT morning).
* A *day exception* is a change to one single day (leave, extra shift, swap,
  cancel, or just a label). Exceptions never change the rotation itself.

Everything here uses only Python's standard library, so it can be tested
without installing anything.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

UTC = timezone.utc

# --- the kinds of day exceptions we understand -------------------------------

EXCEPTION_KINDS = ("leave", "label", "cancel", "extra", "swap")
LEAVE_REASONS = ("vacation", "sick", "public_holiday", "other")


@dataclass(frozen=True)
class ShiftTemplate:
    name: str
    start: time
    end: time


@dataclass
class Rotation:
    """A repeating pattern of weeks.

    anchor_monday: a Monday that is the first day of week 0 of the pattern.
    week_pattern:  one entry per week of the cycle, e.g. ("night", "normal", ...).
                   An entry that is not in `templates` (for example "off") means
                   no rotation shifts that week.
    workdays:      weekday numbers that are worked (0 = Monday ... 6 = Sunday).
    """

    anchor_monday: date
    week_pattern: tuple
    templates: dict
    workdays: tuple = (0, 1, 2, 3, 4)
    timezone: str = "Europe/Amsterdam"

    def __post_init__(self) -> None:
        if self.anchor_monday.weekday() != 0:
            raise ValueError("anchor_monday must be a Monday")
        if not self.week_pattern:
            raise ValueError("week_pattern cannot be empty")

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def week_kind(self, day: date) -> str:
        """Which kind of week the given day falls in (works before the anchor too)."""
        monday = day - timedelta(days=day.weekday())
        index = ((monday - self.anchor_monday).days // 7) % len(self.week_pattern)
        return self.week_pattern[index]


@dataclass
class DayException:
    """A change to one day. `day` is the day the shift STARTS."""

    day: date
    kind: str
    reason: Optional[str] = None  # for kind == "leave"
    label: Optional[str] = None  # free text, e.g. "Moving day" or "Public holiday"
    shift_kind: Optional[str] = None  # "normal" / "night" preset for extra/swap
    start: Optional[time] = None  # explicit times for extra/swap
    end: Optional[time] = None
    note: Optional[str] = None
    id: Optional[int] = None


@dataclass
class Shift:
    day: date  # the day the shift starts
    kind: str
    start: datetime  # timezone-aware
    end: datetime  # timezone-aware (can be on the next day)
    source: str = "rotation"  # rotation / extra / swap
    changed: bool = False
    label: Optional[str] = None

    @property
    def real_hours(self) -> float:
        """Actual elapsed hours (a clock change makes a night 1 hour shorter or longer)."""
        # Python subtracts same-zone datetimes by wall clock and ignores a clock change,
        # so both ends are converted to UTC first.
        return (self.end.astimezone(UTC) - self.start.astimezone(UTC)).total_seconds() / 3600


@dataclass
class DayMarker:
    day: date
    marker: str  # leave / label / cancel
    reason: Optional[str] = None
    label: Optional[str] = None


@dataclass
class Timeline:
    shifts: list = field(default_factory=list)
    markers: list = field(default_factory=list)


# --- building shifts ---------------------------------------------------------


def _make_shift(
    rotation: Rotation,
    day: date,
    kind: str,
    start: time,
    end: time,
    source: str,
    changed: bool,
    label: Optional[str] = None,
) -> Shift:
    tz = rotation.tz
    start_dt = datetime.combine(day, start, tzinfo=tz)
    end_day = day if end > start else day + timedelta(days=1)
    end_dt = datetime.combine(end_day, end, tzinfo=tz)
    return Shift(day, kind, start_dt, end_dt, source, changed, label)


def _rotation_shift(rotation: Rotation, day: date) -> Optional[Shift]:
    if day.weekday() not in rotation.workdays:
        return None
    kind = rotation.week_kind(day)
    template = rotation.templates.get(kind)
    if template is None:
        return None
    return _make_shift(rotation, day, kind, template.start, template.end, "rotation", False)


def _shift_from_exception(rotation: Rotation, exc: DayException) -> Shift:
    if exc.start is not None and exc.end is not None:
        kind = exc.shift_kind or "custom"
        start, end = exc.start, exc.end
    elif exc.shift_kind in rotation.templates:
        template = rotation.templates[exc.shift_kind]
        kind, start, end = exc.shift_kind, template.start, template.end
    else:
        raise ValueError("extra/swap needs a preset shift kind or explicit start and end times")
    return _make_shift(rotation, exc.day, kind, start, end, exc.kind, True, exc.label)


def build_timeline(
    rotation: Rotation,
    exceptions: list,
    start_day: date,
    end_day: date,
) -> Timeline:
    """All shifts STARTING between start_day and end_day (inclusive), with exceptions applied."""
    by_day: dict = {}
    for exc in exceptions:
        by_day.setdefault(exc.day, []).append(exc)

    timeline = Timeline()
    day = start_day
    while day <= end_day:
        base = _rotation_shift(rotation, day)
        extras = []
        for exc in by_day.get(day, []):
            if exc.kind == "leave":
                base = None
                timeline.markers.append(DayMarker(day, "leave", exc.reason, exc.label))
            elif exc.kind == "cancel":
                base = None
                timeline.markers.append(DayMarker(day, "cancel", None, exc.label))
            elif exc.kind == "label":
                timeline.markers.append(DayMarker(day, "label", None, exc.label))
            elif exc.kind == "swap":
                base = _shift_from_exception(rotation, exc)
            elif exc.kind == "extra":
                extras.append(_shift_from_exception(rotation, exc))
        if base is not None:
            timeline.shifts.append(base)
        timeline.shifts.extend(extras)
        day += timedelta(days=1)

    timeline.shifts.sort(key=lambda s: s.start.astimezone(UTC))
    return timeline


def next_shift(
    rotation: Rotation,
    exceptions: list,
    now: datetime,
    horizon_days: int = 120,
):
    """The shift happening now (if any) or the next one to start.

    Returns (shift, in_progress). shift is None if nothing is found within the horizon.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local_now = now.astimezone(rotation.tz)
    # start one day back so a night shift that began yesterday is still found
    start_day = local_now.date() - timedelta(days=1)
    end_day = local_now.date() + timedelta(days=horizon_days)
    timeline = build_timeline(rotation, exceptions, start_day, end_day)
    now_utc = now.astimezone(UTC)
    for shift in timeline.shifts:
        if shift.end.astimezone(UTC) > now_utc:
            return shift, shift.start.astimezone(UTC) <= now_utc
    return None, False
