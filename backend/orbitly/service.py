"""Glue between the rotation engine and the outside world (database, web API).

Kept free of web libraries so it can be tested with plain Python.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Optional

from .rotation import (
    EXCEPTION_KINDS,
    ShiftTemplate,
    LEAVE_REASONS,
    UTC,
    DayException,
    DayMarker,
    Rotation,
    Shift,
)


def parse_hhmm(value: str) -> time:
    try:
        hours, minutes = value.split(":")
        return time(int(hours), int(minutes))
    except (ValueError, AttributeError):
        raise ValueError(f"time must look like 08:30, got {value!r}") from None


def exception_from_payload(payload: dict, rotation: Rotation) -> DayException:
    """Check a request for a day change and turn it into a DayException.

    Raises ValueError with a plain-words message when something is missing.
    """
    kind = payload.get("kind")
    if kind not in EXCEPTION_KINDS:
        raise ValueError(f"kind must be one of: {', '.join(EXCEPTION_KINDS)}")

    day = payload.get("day")
    if isinstance(day, str):
        try:
            day = date.fromisoformat(day)
        except ValueError:
            raise ValueError("day must look like 2026-12-14") from None
    if not isinstance(day, date):
        raise ValueError("day is required")

    reason = payload.get("reason")
    label = (payload.get("label") or "").strip() or None
    shift_kind = payload.get("preset") or payload.get("shift_kind")
    start_raw, end_raw = payload.get("start"), payload.get("end")

    if kind == "leave":
        if reason not in LEAVE_REASONS:
            raise ValueError(f"a leave day needs a reason: {', '.join(LEAVE_REASONS)}")
        if reason == "other" and not label:
            raise ValueError("leave reason 'other' needs a label, for example 'Moving day'")
    elif reason is not None:
        raise ValueError("reason is only used for leave days")

    if kind == "label" and not label:
        raise ValueError("a label day needs a label, for example 'Public holiday'")

    start = end = None
    if kind in ("extra", "swap"):
        if start_raw or end_raw:
            if not (start_raw and end_raw):
                raise ValueError("give both start and end, or use a preset")
            start, end = parse_hhmm(start_raw), parse_hhmm(end_raw)
        elif shift_kind not in rotation.templates:
            raise ValueError(
                f"{kind} needs a preset ({', '.join(rotation.templates)}) or start and end times"
            )
    elif start_raw or end_raw or shift_kind:
        raise ValueError("times and presets are only used for extra shifts and swaps")

    return DayException(
        day=day,
        kind=kind,
        reason=reason,
        label=label,
        shift_kind=shift_kind,
        start=start,
        end=end,
        note=(payload.get("note") or None),
    )


# --- turning things into plain dictionaries for the API ----------------------


def shift_to_dict(shift: Shift) -> dict:
    return {
        "day": shift.day.isoformat(),
        "kind": shift.kind,
        "start": shift.start.isoformat(),
        "end": shift.end.isoformat(),
        "real_hours": shift.real_hours,
        "source": shift.source,
        "changed": shift.changed,
        "label": shift.label,
    }


def marker_to_dict(marker: DayMarker) -> dict:
    return {
        "day": marker.day.isoformat(),
        "marker": marker.marker,
        "reason": marker.reason,
        "label": marker.label,
    }


def exception_to_dict(exc: DayException) -> dict:
    return {
        "id": exc.id,
        "day": exc.day.isoformat(),
        "kind": exc.kind,
        "reason": exc.reason,
        "label": exc.label,
        "preset": exc.shift_kind,
        "start": exc.start.strftime("%H:%M") if exc.start else None,
        "end": exc.end.strftime("%H:%M") if exc.end else None,
        "note": exc.note,
    }


def _minutes(delta_seconds: float) -> int:
    return int(delta_seconds // 60)


def describe_next(shift: Optional[Shift], in_progress: bool, now: datetime) -> dict:
    """The answer to 'what is my next shift?' in plain, ready-to-show form."""
    if shift is None:
        return {"shift": None, "in_progress": False, "summary": "No shift found in the next 120 days."}

    now_utc = now.astimezone(UTC)
    start_utc, end_utc = shift.start.astimezone(UTC), shift.end.astimezone(UTC)
    kind_name = shift.kind.capitalize()
    when = shift.start.strftime("%a %d %b %H:%M")
    if in_progress:
        minutes_left = _minutes((end_utc - now_utc).total_seconds())
        summary = f"{kind_name} shift in progress, ends in {minutes_left // 60} h {minutes_left % 60} min"
        return {
            "shift": shift_to_dict(shift),
            "in_progress": True,
            "ends_in_minutes": minutes_left,
            "summary": summary,
        }
    minutes_to = _minutes((start_utc - now_utc).total_seconds())
    days, rest = divmod(minutes_to, 24 * 60)
    parts = []
    if days:
        parts.append(f"{days} d")
    parts.append(f"{rest // 60} h {rest % 60} min")
    return {
        "shift": shift_to_dict(shift),
        "in_progress": False,
        "starts_in_minutes": minutes_to,
        "summary": f"{kind_name} shift starts {when} (in {' '.join(parts)})",
    }


# --- a person's own rotation ---------------------------------------------------

WEEK_KINDS = ("normal", "night", "off")
MAX_WEEKS = 12


def rotation_from_payload(payload: dict, base: Rotation) -> Rotation:
    """Check a request that sets your own rotation and build it. The time zone stays the one of `base`.

    Raises ValueError with a plain-words message when something is wrong.
    """
    pattern = payload.get("week_pattern")
    if not isinstance(pattern, list) or not pattern:
        raise ValueError("week_pattern needs at least one week")
    if len(pattern) > MAX_WEEKS:
        raise ValueError(f"a rotation can have at most {MAX_WEEKS} weeks")
    for kind in pattern:
        if kind not in WEEK_KINDS:
            raise ValueError(f"each week must be one of: {', '.join(WEEK_KINDS)}")
    if all(kind == "off" for kind in pattern):
        raise ValueError("at least one week must have shifts")

    raw_anchor = payload.get("anchor_monday")
    try:
        anchor = date.fromisoformat(raw_anchor)
    except (TypeError, ValueError):
        raise ValueError("anchor_monday must look like 2026-12-07") from None
    if anchor.weekday() != 0:
        raise ValueError("week 1 must start on a Monday")

    workdays = payload.get("workdays")
    if (not isinstance(workdays, list) or not workdays
            or any(not isinstance(d, int) or isinstance(d, bool) or d < 0 or d > 6 for d in workdays)):
        raise ValueError("workdays must be a list of days, 0 (Monday) to 6 (Sunday)")

    templates = {}
    given = payload.get("templates")
    if not isinstance(given, dict):
        raise ValueError("templates needs the times of the normal and the night shift")
    for name in ("normal", "night"):
        entry = given.get(name)
        if not isinstance(entry, dict):
            raise ValueError(f"the {name} shift needs a start and an end time")
        start, end = parse_hhmm(entry.get("start")), parse_hhmm(entry.get("end"))
        if start == end:
            raise ValueError(f"the {name} shift cannot start and end at the same time")
        templates[name] = ShiftTemplate(name, start, end)

    return Rotation(
        anchor_monday=anchor,
        week_pattern=tuple(pattern),
        templates=templates,
        workdays=tuple(sorted(set(workdays))),
        timezone=base.timezone,
    )


def rotation_to_dict(rotation: Rotation) -> dict:
    return {
        "anchor_monday": rotation.anchor_monday.isoformat(),
        "week_pattern": list(rotation.week_pattern),
        "workdays": list(rotation.workdays),
        "timezone": rotation.timezone,
        "templates": {
            name: {"start": t.start.strftime("%H:%M"), "end": t.end.strftime("%H:%M")}
            for name, t in rotation.templates.items()
        },
    }
