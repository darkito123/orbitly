"""The Orbitly web API (FastAPI).

Start it with:   uvicorn orbitly.main:app --reload
Then open:       http://127.0.0.1:8000/docs   (a page where you can try every endpoint)
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from fastapi import Body, FastAPI, HTTPException, Query, Response
from fastapi.staticfiles import StaticFiles

from . import db
from .config import DEFAULT_ROTATION
from .events import (
    event_from_payload,
    event_to_dict,
    expand_series,
    find_clashes,
    parse_day,
    series_from_event,
    series_from_payload,
)
from .export import to_csv
from .rotation import UTC, build_timeline, next_shift
from .service import (
    describe_next,
    exception_from_payload,
    exception_to_dict,
    marker_to_dict,
    shift_to_dict,
)

app = FastAPI(
    title="Orbitly",
    description="Know your next shift. Step 1: rotation, day changes and 'what is next'.",
    version="0.1.0",
)

ROTATION = DEFAULT_ROTATION
MAX_RANGE_DAYS = 366


def _now() -> datetime:
    return datetime.now(ROTATION.tz)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/rotation")
def get_rotation() -> dict:
    """The rotation that is in use (Joseph's, for now)."""
    return {
        "anchor_monday": ROTATION.anchor_monday.isoformat(),
        "week_pattern": list(ROTATION.week_pattern),
        "workdays": list(ROTATION.workdays),
        "timezone": ROTATION.timezone,
        "templates": {
            name: {"start": t.start.strftime("%H:%M"), "end": t.end.strftime("%H:%M")}
            for name, t in ROTATION.templates.items()
        },
    }


@app.get("/next")
def get_next(
    now: Optional[datetime] = Query(
        None, description="Pretend it is this moment (with time zone, e.g. 2026-12-09T00:19:00+01:00). Handy for testing."
    ),
) -> dict:
    """What is my next shift? (Or the one I am in right now.)"""
    moment = now or _now()
    if moment.tzinfo is None:
        raise HTTPException(422, "now needs a time zone, for example 2026-12-09T00:19:00+01:00")
    conn = db.connect()
    try:
        exceptions = db.list_exceptions(conn)
    finally:
        conn.close()
    shift, in_progress = next_shift(ROTATION, exceptions, moment)
    return describe_next(shift, in_progress, moment.astimezone(ROTATION.tz))


@app.get("/shifts")
def get_shifts(
    start: Optional[date] = Query(None, description="First day, default today"),
    end: Optional[date] = Query(None, description="Last day, default 13 days after start"),
) -> dict:
    """All shifts that START between two days, with your day changes applied."""
    first = start or _now().date()
    last = end or first + timedelta(days=13)
    if last < first:
        raise HTTPException(422, "end must not be before start")
    if (last - first).days > MAX_RANGE_DAYS:
        raise HTTPException(422, f"ask for at most {MAX_RANGE_DAYS} days at a time")
    conn = db.connect()
    try:
        exceptions = db.list_exceptions(conn, start=first, end=last)
    finally:
        conn.close()
    timeline = build_timeline(ROTATION, exceptions, first, last)
    return {
        "start": first.isoformat(),
        "end": last.isoformat(),
        "shifts": [shift_to_dict(s) for s in timeline.shifts],
        "markers": [marker_to_dict(m) for m in timeline.markers],
    }


@app.get("/exceptions")
def get_exceptions(start: Optional[date] = None, end: Optional[date] = None) -> list:
    """Every day change you made (leave, extra shifts, swaps ...)."""
    conn = db.connect()
    try:
        return [exception_to_dict(e) for e in db.list_exceptions(conn, start=start, end=end)]
    finally:
        conn.close()


@app.post("/exceptions", status_code=201)
def create_exception(
    payload: dict = Body(
        ...,
        examples=[
            {"day": "2026-12-14", "kind": "leave", "reason": "vacation"},
            {"day": "2026-12-19", "kind": "extra", "preset": "normal"},
            {"day": "2026-12-25", "kind": "label", "label": "Public holiday"},
            {"day": "2026-12-16", "kind": "swap", "preset": "night"},
            {"day": "2026-12-17", "kind": "cancel"},
            {"day": "2026-12-18", "kind": "extra", "start": "14:00", "end": "18:00"},
        ],
    ),
) -> dict:
    """Add a change to one day. kind: leave, label, cancel, extra or swap."""
    try:
        exc = exception_from_payload(payload, ROTATION)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    conn = db.connect()
    try:
        saved = db.add_exception(conn, exc)
    finally:
        conn.close()
    return exception_to_dict(saved)


@app.put("/exceptions/{exception_id}")
def edit_exception(exception_id: int, payload: dict = Body(...)) -> dict:
    """Change a day change you made earlier."""
    try:
        exc = exception_from_payload(payload, ROTATION)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    conn = db.connect()
    try:
        if not db.update_exception(conn, exception_id, exc):
            raise HTTPException(404, "no such change")
    finally:
        conn.close()
    return exception_to_dict(exc)


@app.delete("/exceptions/{exception_id}", status_code=204)
def undo_exception(exception_id: int) -> Response:
    """Undo a day change."""
    conn = db.connect()
    try:
        removed = db.delete_exception(conn, exception_id)
    finally:
        conn.close()
    if not removed:
        raise HTTPException(404, "no such change")
    return Response(status_code=204)


# --- meetings and life items ---------------------------------------------------


def _timeline_with_neighbours(conn, first: date, last: date):
    """Shifts for a range plus the day before, so a night shift that began yesterday still counts."""
    before = first - timedelta(days=1)
    exceptions = db.list_exceptions(conn, start=before, end=last)
    return build_timeline(ROTATION, exceptions, before, last)


def _load_events(conn, first: date, last: date) -> list:
    """One-off items plus the occurrences of repeating series, in time order."""
    events = db.list_events(conn, start=first, end=last)
    series_list = db.list_series(conn, until=last)
    skips = db.list_skips(conn, [s.id for s in series_list])
    for series in series_list:
        events.extend(expand_series(series, skips[series.id], first, last, ROTATION.tz))
    events.sort(key=lambda e: (e.start.astimezone(UTC), e.key))
    return events


def _events_with_clashes(conn, first: date, last: date) -> list:
    events = _load_events(conn, first, last)
    shifts = _timeline_with_neighbours(conn, first, last).shifts
    clashes = find_clashes(events, shifts)
    return [event_to_dict(e, clashes[e.key]) for e in events]


@app.get("/events")
def get_events(
    start: Optional[date] = Query(None, description="First day, default today"),
    end: Optional[date] = Query(None, description="Last day, default same as start"),
) -> list:
    """Meetings and life items for a range of days (repeats included), each with what it clashes with."""
    first = start or _now().date()
    last = end or first
    if last < first:
        raise HTTPException(422, "end must not be before start")
    if (last - first).days > MAX_RANGE_DAYS:
        raise HTTPException(422, f"ask for at most {MAX_RANGE_DAYS} days at a time")
    conn = db.connect()
    try:
        return _events_with_clashes(conn, first, last)
    finally:
        conn.close()


@app.post("/events", status_code=201)
def create_event(
    payload: dict = Body(
        ...,
        examples=[
            {"kind": "meeting", "day": "2026-12-15", "title": "Shop floor", "start": "15:00", "end": "15:15",
             "needs_office": True, "repeat": {"every_weeks": 1, "until": "2027-03-31"}},
            {"kind": "meeting", "day": "2026-12-17", "start": "15:00", "end": "15:15", "optional": True,
             "repeat": {"every_weeks": 1, "count": 10}},
            {"kind": "life", "day": "2026-12-14", "title": "Package delivery", "start": "13:00", "end": "17:00"},
        ],
    ),
) -> dict:
    """Add a meeting or a life item. Add "repeat" (every_weeks plus either until or count) for a repeating one."""
    try:
        event = event_from_payload(payload, ROTATION)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    conn = db.connect()
    try:
        if event.repeat is not None:
            series = db.add_series(conn, series_from_event(event))
            key = f"s{series.id}:{event.day.isoformat()}"
        else:
            saved = db.add_event(conn, event)
            key = saved.key
        day_items = _events_with_clashes(conn, event.day, event.day)
    finally:
        conn.close()
    return next(item for item in day_items if item["key"] == key)


@app.put("/events/{event_id}")
def edit_event(event_id: int, payload: dict = Body(...)) -> dict:
    """Change a one-off meeting or life item."""
    try:
        event = event_from_payload({**payload, "repeat": None}, ROTATION)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    conn = db.connect()
    try:
        if not db.update_event(conn, event_id, event):
            raise HTTPException(404, "no such item")
        day_items = _events_with_clashes(conn, event.day, event.day)
    finally:
        conn.close()
    return next(item for item in day_items if item["key"] == f"e{event_id}")


@app.delete("/events/{event_id}", status_code=204)
def delete_event(event_id: int) -> Response:
    """Remove a one-off meeting or life item."""
    conn = db.connect()
    try:
        removed = db.delete_event(conn, event_id)
    finally:
        conn.close()
    if not removed:
        raise HTTPException(404, "no such item")
    return Response(status_code=204)


# --- repeating series ----------------------------------------------------------


@app.put("/series/{series_id}")
def edit_series(series_id: int, payload: dict = Body(...)) -> dict:
    """Change every occurrence of a repeating meeting (title, times, office, optional, how long it repeats)."""
    conn = db.connect()
    try:
        current = db.get_series(conn, series_id)
        if current is None:
            raise HTTPException(404, "no such repeating meeting")
        try:
            series = series_from_payload(payload, current.start_day)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        db.update_series(conn, series_id, series)
    finally:
        conn.close()
    return {"series_id": series_id, "updated": True}


@app.delete("/series/{series_id}", status_code=204)
def delete_series(series_id: int) -> Response:
    """Remove a repeating meeting, every occurrence."""
    conn = db.connect()
    try:
        removed = db.delete_series(conn, series_id)
    finally:
        conn.close()
    if not removed:
        raise HTTPException(404, "no such repeating meeting")
    return Response(status_code=204)


@app.post("/series/{series_id}/skips", status_code=201)
def skip_occurrence(series_id: int, payload: dict = Body(..., examples=[{"day": "2026-12-22"}])) -> dict:
    """Remove just one occurrence of a repeating meeting."""
    try:
        day = parse_day(payload.get("day"))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    conn = db.connect()
    try:
        if db.get_series(conn, series_id) is None:
            raise HTTPException(404, "no such repeating meeting")
        db.add_skip(conn, series_id, day)
    finally:
        conn.close()
    return {"series_id": series_id, "day": day.isoformat()}


@app.delete("/series/{series_id}/skips/{day}", status_code=204)
def restore_occurrence(series_id: int, day: date) -> Response:
    """Bring back one occurrence that was removed (this is the Undo of a single removal)."""
    conn = db.connect()
    try:
        removed = db.remove_skip(conn, series_id, day)
    finally:
        conn.close()
    if not removed:
        raise HTTPException(404, "that occurrence was not removed")
    return Response(status_code=204)


# --- your data: export and delete ----------------------------------------------


@app.get("/export.json")
def export_json() -> Response:
    """Everything you entered, as one JSON file."""
    conn = db.connect()
    try:
        exceptions = db.list_exceptions(conn)
        events = db.list_events(conn)
        series_list = db.list_series(conn)
        skips = db.list_skips(conn, [s.id for s in series_list])
    finally:
        conn.close()
    body = {
        "exported_at": _now().isoformat(),
        "rotation": get_rotation(),
        "day_changes": [exception_to_dict(e) for e in exceptions],
        "events": [event_to_dict(e) for e in events],
        "repeating": [
            {
                "series_id": s.id,
                "kind": s.kind,
                "title": s.title,
                "first_day": s.start_day.isoformat(),
                "start": s.start.strftime("%H:%M"),
                "end": s.end.strftime("%H:%M"),
                "every_weeks": s.every_weeks,
                "until": s.until.isoformat() if s.until else None,
                "count": s.count,
                "needs_office": s.needs_office,
                "optional": s.optional,
                "removed_days": sorted(d.isoformat() for d in skips[s.id]),
            }
            for s in series_list
        ],
    }
    return Response(
        json.dumps(body, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="orbitly-export.json"'},
    )


@app.get("/export.csv")
def export_csv(
    start: Optional[date] = Query(None, description="First day, default today"),
    end: Optional[date] = Query(None, description="Last day, default one year after start"),
) -> Response:
    """Shifts, day changes, meetings (repeats included) and life items for a range, as a CSV file."""
    first = start or _now().date()
    last = end or first + timedelta(days=364)
    if last < first or (last - first).days > MAX_RANGE_DAYS:
        raise HTTPException(422, f"choose a range of at most {MAX_RANGE_DAYS} days")
    conn = db.connect()
    try:
        exceptions = db.list_exceptions(conn, start=first, end=last)
        events = _load_events(conn, first, last)
    finally:
        conn.close()
    timeline = build_timeline(ROTATION, exceptions, first, last)
    return Response(
        to_csv(timeline.shifts, timeline.markers, events),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="orbitly-calendar.csv"'},
    )


@app.delete("/data")
def delete_my_data() -> dict:
    """Delete everything you entered (day changes, meetings, repeats, life items). Your rotation stays."""
    conn = db.connect()
    try:
        return db.delete_all_user_data(conn)
    finally:
        conn.close()


# The web app (the screens). Mounted last so the API routes above win.
WEB_DIR = Path(__file__).resolve().parents[2] / "web"
if WEB_DIR.is_dir():
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
