"""Meetings and life items (deliveries, appointments) and the clashes between them and shifts.

Meetings added by hand today; calendar sync (Outlook) will fill the same shape later,
and from a work calendar it will only ever bring times, never titles or attendees.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

from .rotation import UTC, Rotation, Shift
from .service import parse_hhmm

EVENT_KINDS = ("meeting", "life")
MAX_TITLE = 80


@dataclass
class Event:
    day: date  # the day it starts (items cannot cross midnight yet)
    kind: str  # meeting / life
    title: str
    start: datetime  # timezone-aware
    end: datetime
    needs_office: bool = False
    source: str = "manual"
    id: Optional[int] = None


def event_from_payload(payload: dict, rotation: Rotation) -> Event:
    """Check a request to add a meeting or life item. Raises ValueError in plain words."""
    kind = payload.get("kind")
    if kind not in EVENT_KINDS:
        raise ValueError(f"kind must be one of: {', '.join(EVENT_KINDS)}")

    day = payload.get("day")
    if isinstance(day, str):
        try:
            day = date.fromisoformat(day)
        except ValueError:
            raise ValueError("day must look like 2026-12-14") from None
    if not isinstance(day, date):
        raise ValueError("day is required")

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

    return Event(
        day=day,
        kind=kind,
        title=title,
        start=datetime.combine(day, start_t, tzinfo=rotation.tz),
        end=datetime.combine(day, end_t, tzinfo=rotation.tz),
        needs_office=(kind == "meeting" and payload.get("needs_office") is True),
    )


def overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    """True when two time ranges share any time. Touching ends (one ends as the other starts) is not a clash."""
    return a_start.astimezone(UTC) < b_end.astimezone(UTC) and b_start.astimezone(UTC) < a_end.astimezone(UTC)


def _inside(event: Event, shift: Shift) -> bool:
    return shift.start.astimezone(UTC) <= event.start.astimezone(UTC) and event.end.astimezone(UTC) <= shift.end.astimezone(UTC)


def find_clashes(events: list, shifts: list) -> dict:
    """For each event id, what needs attention.

    * A life item (delivery, appointment) clashes with a shift it overlaps.
    * A meeting during a shift is normal (it is work), so it is NOT a clash with the shift.
      A meeting that is not fully inside a shift is flagged "off-shift": for example a
      10:00 meeting during a night week, or a meeting on a free day.
    * Any two items that overlap clash with each other.
    """
    result: dict = {event.id: [] for event in events}
    for event in events:
        if event.kind == "meeting":
            if not any(_inside(event, shift) for shift in shifts):
                result[event.id].append({"with": "off-shift", "label": "your shift hours"})
        else:
            for shift in shifts:
                if overlaps(event.start, event.end, shift.start, shift.end):
                    result[event.id].append({"with": "shift", "label": f"{shift.kind.capitalize()} shift"})
        for other in events:
            if other is not event and overlaps(event.start, event.end, other.start, other.end):
                result[event.id].append({"with": "event", "label": other.title})
    return result


def event_to_dict(event: Event, clashes: Optional[list] = None) -> dict:
    return {
        "id": event.id,
        "kind": event.kind,
        "title": event.title,
        "day": event.day.isoformat(),
        "start": event.start.isoformat(),
        "end": event.end.isoformat(),
        "needs_office": event.needs_office,
        "source": event.source,
        "clashes": clashes or [],
    }
