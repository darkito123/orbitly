"""Glue between the rotation engine and the outside world (database, web API).

Kept free of web libraries so it can be tested with plain Python.
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Optional

from .rotation import (
    EXCEPTION_KINDS,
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
