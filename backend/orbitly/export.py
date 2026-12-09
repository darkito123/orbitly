"""Export of the user's own data (JSON for everything, CSV for a calendar range)."""

from __future__ import annotations

import csv
import io
from datetime import datetime, time, timezone

from .rotation import UTC

_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def _safe(value: str) -> str:
    """Spreadsheet programs run text that starts with = + - @ as a formula. Defuse it."""
    return "'" + value if value.startswith(_FORMULA_STARTS) else value


def _marker_text(marker) -> str:
    if marker.marker == "leave":
        return marker.label if marker.reason == "other" and marker.label else (marker.reason or "leave").replace("_", " ")
    if marker.marker == "cancel":
        return "shift cancelled"
    return marker.label or "label"


def to_csv(shifts: list, markers: list, events: list) -> str:
    rows = []
    for shift in shifts:
        rows.append((shift.start.astimezone(UTC), [
            "shift", f"{shift.kind.capitalize()} shift", shift.start.isoformat(), shift.end.isoformat(),
            shift.source if shift.changed else "",
        ]))
    for marker in markers:
        when = datetime.combine(marker.day, time.min, tzinfo=timezone.utc)
        rows.append((when, ["day change", _marker_text(marker), marker.day.isoformat(), "", marker.marker]))
    for event in events:
        details = []
        if event.needs_office:
            details.append("in the office")
        if event.optional:
            details.append("optional")
        if event.series_id is not None:
            details.append("repeating")
        rows.append((event.start.astimezone(UTC), [
            event.kind, event.title, event.start.isoformat(), event.end.isoformat(), ", ".join(details),
        ]))
    rows.sort(key=lambda item: item[0])

    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["type", "title", "start", "end", "details"])
    for _, cells in rows:
        writer.writerow([_safe(cell) for cell in cells])
    return out.getvalue()
