"""Meetings and life items (deliveries, appointments), repeating series, and clashes.

* A one-off item is one record.
* A repeating meeting is ONE record (a "series": first day, how often, when it ends).
  The occurrences are worked out when you look at a week, never stored one by one,
  so editing a series changes every occurrence at once.
* Removing a single occurrence stores a "skip" for that day.

Meetings added by hand today; calendar sync (Outlook) will fill the same shape later,
and from a work calendar it will only ever bring times, never titles or attendees.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from .rotation import UTC, Rotation, Shift
from .service import parse_hhmm

EVENT_KINDS = ("meeting", "life")
MAX_TITLE = 80
MAX_COUNT = 200
MAX_SPAN_DAYS = 3 * 366
ALLOWED_EVERY = (1, 2, 3, 4)


@dataclass
class Repeat:
    every_weeks: int = 1
    until: Optional[date] = None  # last possible day
    count: Optional[int] = None  # total number of occurrences, the first one included


@dataclass
class Event:
    day: date  # the day it starts (items cannot cross midnight yet)
    kind: str  # meeting / life
    title: str
    start: datetime  # timezone-aware
    end: datetime
    needs_office: bool = False
    optional: bool = False  # "not mandatory"
    source: str = "manual"
    id: Optional[int] = None
    series_id: Optional[int] = None
    repeat: Optional[Repeat] = None

    @property
    def key(self) -> str:
        """A unique name for this item, also for single occurrences of a series."""
        if self.series_id is not None:
            return f"s{self.series_id}:{self.day.isoformat()}"
        return f"e{self.id}"


@dataclass
class Series:
    kind: str
    title: str
    start_day: date
    start: time
    end: time
    every_weeks: int
    until: Optional[date]
    count: Optional[int]
    needs_office: bool = False
    optional: bool = False
    id: Optional[int] = None


# --- reading requests --------------------------------------------------------


def parse_day(value, what: str = "day") -> date:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ValueError(f"{what} must look like 2026-12-14") from None
    raise ValueError(f"{what} is required")


def _parse_common(payload: dict) -> tuple:
    kind = payload.get("kind")
    if kind not in EVENT_KINDS:
        raise ValueError(f"kind must be one of: {', '.join(EVENT_KINDS)}")
    day = parse_day(payload.get("day"))

    title = (payload.get("title") or "").strip()
    if len(title) > MAX_TITLE:
        raise ValueError(f"the title can be at most {MAX_TITLE} characters")
    if not title:
        if kind == "life":
            raise ValueError("give the item a title, for example 'Package delivery'")
        title = "Meeting"

    if not payload.get("start") or not payload.get("end"):
        raise ValueError("give both a start and an end time")
    start_t, end_t = parse_hhmm(payload["start"]), parse_hhmm(payload["end"])
    if end_t <= start_t:
        raise ValueError("the end must be after the start (items cannot cross midnight yet)")

    needs_office = kind == "meeting" and payload.get("needs_office") is True
    optional = kind == "meeting" and payload.get("optional") is True
    return kind, day, title, start_t, end_t, needs_office, optional


def parse_repeat(raw, start_day: date) -> Repeat:
    if not isinstance(raw, dict):
        raise ValueError("repeat needs how often and when it stops")
    every = raw.get("every_weeks", 1)
    if every not in ALLOWED_EVERY:
        raise ValueError("repeat every 1 to 4 weeks")
    until, count = raw.get("until"), raw.get("count")
    if until and count is not None:
        raise ValueError("choose either a number of times or an end date, not both")
    if not until and count is None:
        raise ValueError("say when it stops: a number of times or an end date")
    if until:
        until = parse_day(until, "the end date")
        if until < start_day:
            raise ValueError("the end date must not be before the first day")
        if (until - start_day).days > MAX_SPAN_DAYS:
            raise ValueError("repeat for at most 3 years")
        return Repeat(every, until, None)
    if not isinstance(count, int) or isinstance(count, bool) or not 2 <= count <= MAX_COUNT:
        raise ValueError(f"the number of times must be between 2 and {MAX_COUNT}")
    return Repeat(every, None, count)


def event_from_payload(payload: dict, rotation: Rotation) -> Event:
    """Check a request to add a meeting or life item. A repeat rule, if any, is kept on event.repeat."""
    kind, day, title, start_t, end_t, needs_office, optional = _parse_common(payload)
    repeat = parse_repeat(payload["repeat"], day) if payload.get("repeat") else None
    return Event(
        day=day,
        kind=kind,
        title=title,
        start=datetime.combine(day, start_t, tzinfo=rotation.tz),
        end=datetime.combine(day, end_t, tzinfo=rotation.tz),
        needs_office=needs_office,
        optional=optional,
        repeat=repeat,
    )


def series_from_payload(payload: dict, start_day: date) -> Series:
    """Check a request to change a whole series. The first day of a series does not change."""
    merged = dict(payload)
    merged["day"] = start_day
    kind, day, title, start_t, end_t, needs_office, optional = _parse_common(merged)
    repeat = parse_repeat(payload.get("repeat"), start_day)
    return Series(kind, title, day, start_t, end_t, repeat.every_weeks, repeat.until, repeat.count, needs_office, optional)


def series_from_event(event: Event) -> Series:
    repeat = event.repeat
    return Series(
        kind=event.kind,
        title=event.title,
        start_day=event.day,
        start=event.start.timetz().replace(tzinfo=None),
        end=event.end.timetz().replace(tzinfo=None),
        every_weeks=repeat.every_weeks,
        until=repeat.until,
        count=repeat.count,
        needs_office=event.needs_office,
        optional=event.optional,
    )


# --- repeating series --------------------------------------------------------


def expand_series(series: Series, skips: set, first: date, last: date, tz: ZoneInfo) -> list:
    """The occurrences of a series that START between first and last (inclusive)."""
    step = 7 * series.every_weeks
    index = 0
    if first > series.start_day:
        index = -(-(first - series.start_day).days // step)  # round up
    result = []
    while True:
        day = series.start_day + timedelta(days=index * step)
        if day > last:
            break
        if series.until is not None and day > series.until:
            break
        if series.count is not None and index >= series.count:
            break
        if day >= first and day not in skips:
            result.append(Event(
                day=day,
                kind=series.kind,
                title=series.title,
                start=datetime.combine(day, series.start, tzinfo=tz),
                end=datetime.combine(day, series.end, tzinfo=tz),
                needs_office=series.needs_office,
                optional=series.optional,
                source="series",
                series_id=series.id,
                repeat=Repeat(series.every_weeks, series.until, series.count),
            ))
        index += 1
    return result


def describe_repeat(repeat: Repeat) -> str:
    every = "Every week" if repeat.every_weeks == 1 else f"Every {repeat.every_weeks} weeks"
    if repeat.until:
        return f"{every}, until {repeat.until.day} {repeat.until.strftime('%b %Y')}"
    return f"{every}, {repeat.count} times"


# --- clashes -----------------------------------------------------------------


def overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    """True when two time ranges share any time. Touching ends (one ends as the other starts) is not a clash."""
    return a_start.astimezone(UTC) < b_end.astimezone(UTC) and b_start.astimezone(UTC) < a_end.astimezone(UTC)


def _inside(event: Event, shift: Shift) -> bool:
    return shift.start.astimezone(UTC) <= event.start.astimezone(UTC) and event.end.astimezone(UTC) <= shift.end.astimezone(UTC)


def find_clashes(events: list, shifts: list) -> dict:
    """For each event key, what needs attention.

    * A life item (delivery, appointment) clashes with a shift it overlaps.
    * A meeting during a shift is normal (it is work), so it is NOT a clash with the shift.
      A meeting that is not fully inside a shift is flagged "off-shift": for example a
      10:00 meeting during a night week, or a meeting on a free day.
    * Any two items that overlap clash with each other.
    """
    result: dict = {event.key: [] for event in events}
    for event in events:
        if event.kind == "meeting":
            if not any(_inside(event, shift) for shift in shifts):
                result[event.key].append({"with": "off-shift", "label": "your shift hours"})
        else:
            for shift in shifts:
                if overlaps(event.start, event.end, shift.start, shift.end):
                    result[event.key].append({"with": "shift", "label": f"{shift.kind.capitalize()} shift"})
        for other in events:
            if other is not event and overlaps(event.start, event.end, other.start, other.end):
                result[event.key].append({"with": "event", "label": other.title})
    return result


def event_to_dict(event: Event, clashes: Optional[list] = None) -> dict:
    repeat = None
    if event.repeat is not None:
        repeat = {
            "every_weeks": event.repeat.every_weeks,
            "until": event.repeat.until.isoformat() if event.repeat.until else None,
            "count": event.repeat.count,
            "text": describe_repeat(event.repeat),
        }
    return {
        "id": event.id,
        "series_id": event.series_id,
        "key": event.key,
        "kind": event.kind,
        "title": event.title,
        "day": event.day.isoformat(),
        "start": event.start.isoformat(),
        "end": event.end.isoformat(),
        "needs_office": event.needs_office,
        "optional": event.optional,
        "source": event.source,
        "repeat": repeat,
        "clashes": clashes or [],
    }
