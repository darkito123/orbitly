"""The Orbitly web API (FastAPI).

Start it with:   uvicorn orbitly.main:app --reload
Then open:       http://127.0.0.1:8000/docs   (a page where you can try every endpoint)
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import auth, db, oidc, outlook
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


# --- who is asking ---------------------------------------------------------------
# Every route that shows or changes data asks `current_user` first and gets a
# user number (or a 401, and the web app then shows the sign-in screen).

NO_STORE = {"Cache-Control": "no-store"}
_http = oidc.Http()  # the real internet; tests swap it for a fake


def _session_user(request: Request, cfg: auth.Settings):
    user = auth.read_session(cfg, request.cookies.get(auth.SESSION_COOKIE))
    if user is None:
        return None
    conn = db.connect()
    try:
        return user if db.user_exists(conn, user) else None
    finally:
        conn.close()


def current_user(request: Request) -> int:
    user = _session_user(request, auth.settings())
    if user is None:
        raise HTTPException(401, "Sign in to continue.")
    return user


def _cookie_options(cfg: auth.Settings) -> dict:
    return {"httponly": True, "samesite": "lax", "secure": cfg.secure_cookies}


def _set_session(response: Response, cfg: auth.Settings, user: int) -> None:
    response.set_cookie(auth.SESSION_COOKIE, auth.make_session(cfg, user), max_age=auth.SESSION_DAYS * 86400,
                        path="/", **_cookie_options(cfg))


def _sign_in_failed(code: str) -> RedirectResponse:
    return RedirectResponse(f"/?signin_error={code}", status_code=303, headers=NO_STORE)


@app.get("/auth/me")
def auth_me(request: Request) -> Response:
    """Am I signed in, and which sign-in buttons exist?"""
    cfg = auth.settings()
    user = _session_user(request, cfg)
    body = {
        "signed_in": user is not None,
        "providers": [{"id": p, "name": auth.PROVIDER_NAMES[p]} for p in cfg.configured()],
        "dev": auth.dev_login_allowed(cfg),
    }
    if user is not None:
        conn = db.connect()
        try:
            body["profile"] = db.get_profile(conn, user)
        finally:
            conn.close()
    return Response(json.dumps(body), media_type="application/json", headers=NO_STORE)


@app.get("/auth/dev/login")
def dev_sign_in() -> RedirectResponse:
    """A test sign-in for this computer only. Off unless ORBITLY_DEV_LOGIN=1 and the address is localhost."""
    cfg = auth.settings()
    if not auth.dev_login_allowed(cfg):
        raise HTTPException(404, "Not found")
    conn = db.connect()
    try:
        user = db.find_user(conn, "dev", "dev") or db.create_user(conn, "dev", "dev")
    finally:
        conn.close()
    response = RedirectResponse("/", status_code=303, headers=NO_STORE)
    _set_session(response, cfg, user)
    return response


@app.get("/auth/{provider}/login")
def sign_in(provider: str) -> RedirectResponse:
    """Send the browser to Google or Microsoft."""
    cfg = auth.settings()
    if provider not in cfg.keys:
        raise HTTPException(404, "That sign-in is not set up.")
    client_id = cfg.keys[provider][0]
    try:
        address, remembered = oidc.start(provider, client_id, f"{cfg.base_url}/auth/{provider}/callback", _http,
                                         scope="openid profile" if provider == "google" else "openid")
    except oidc.SignInError as error:
        return _sign_in_failed(error.code)
    response = RedirectResponse(address, status_code=303, headers=NO_STORE)
    response.set_cookie(auth.OAUTH_COOKIE, auth.make_oauth_state(cfg, remembered), max_age=auth.OAUTH_MINUTES * 60,
                        path="/auth", **_cookie_options(cfg))
    return response


@app.get("/auth/{provider}/callback")
def sign_in_callback(
    provider: str,
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
) -> RedirectResponse:
    """Google or Microsoft sends the browser back here."""
    cfg = auth.settings()
    if provider not in cfg.keys:
        raise HTTPException(404, "That sign-in is not set up.")

    def finished(response: RedirectResponse) -> RedirectResponse:
        response.delete_cookie(auth.OAUTH_COOKIE, path="/auth")  # a sign-in attempt can only be used once
        return response

    if error or not code:
        return finished(_sign_in_failed("cancelled"))
    remembered = auth.read_oauth_state(cfg, request.cookies.get(auth.OAUTH_COOKIE))
    client_id, client_secret = cfg.keys[provider]
    if remembered and remembered.get("link") == "outlook":
        return finished(_finish_outlook_connect(request, cfg, code, state, remembered, client_id, client_secret))
    profile: dict = {}
    try:
        subject = oidc.finish(
            provider, code=code, returned_state=state or "", remembered=remembered,
            client_id=client_id, client_secret=client_secret,
            redirect_uri=f"{cfg.base_url}/auth/{provider}/callback", http=_http, profile=profile,
        )
    except oidc.SignInError as failure:
        return finished(_sign_in_failed(failure.code))
    conn = db.connect()
    try:
        user = db.find_user(conn, provider, subject)
        if user is None:
            if db.real_user_count(conn) > 0 and not cfg.allow_signups:
                return finished(_sign_in_failed("closed"))
            user = db.create_user(conn, provider, subject)
        if profile:
            db.set_profile(conn, user, profile.get("name"), profile.get("picture"))
    finally:
        conn.close()
    response = RedirectResponse(f"/?signed_in={provider}", status_code=303, headers=NO_STORE)
    _set_session(response, cfg, user)
    return finished(response)


def _outlook_failed(code: str) -> RedirectResponse:
    return RedirectResponse(f"/?outlook_error={code}", status_code=303, headers=NO_STORE)


def _finish_outlook_connect(request, cfg, code, state, remembered, client_id, client_secret) -> RedirectResponse:
    """Microsoft is back after "Connect Outlook". The person must still be signed in to Orbitly."""
    user = _session_user(request, cfg)
    if user is None:
        return _outlook_failed("expired")
    tokens: dict = {}
    try:
        oidc.finish(
            "microsoft", code=code, returned_state=state or "", remembered=remembered,
            client_id=client_id, client_secret=client_secret,
            redirect_uri=f"{cfg.base_url}/auth/microsoft/callback", http=_http, tokens_out=tokens,
        )
        conn = db.connect()
        try:
            outlook.connect(conn, user, cfg.secret, tokens)
            outlook.sync(conn, user, secret=cfg.secret, client_id=client_id, client_secret=client_secret,
                         http=_http, now=_now(), tz=ROTATION.tz)
        finally:
            conn.close()
    except oidc.SignInError as failure:
        return _outlook_failed(failure.code)
    return RedirectResponse("/?outlook=connected", status_code=303, headers=NO_STORE)


@app.post("/auth/logout", status_code=204)
def sign_out() -> Response:
    response = Response(status_code=204, headers=NO_STORE)
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return response


@app.delete("/auth/account")
def delete_account(user: int = Depends(current_user)) -> Response:
    """Delete my account and everything in it."""
    conn = db.connect()
    try:
        removed = db.delete_user(conn, user)
    finally:
        conn.close()
    response = Response(json.dumps(removed), media_type="application/json", headers=NO_STORE)
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return response


# --- Outlook calendar (times only) ------------------------------------------------


def _outlook_status(conn, cfg, user: int) -> dict:
    link = db.get_outlook_link(conn, user)
    return {
        "available": "microsoft" in cfg.keys,
        "connected": link is not None,
        "needs_reconnect": bool(link and link["state"] == "reconnect"),
        "last_sync": link["last_sync"] if link else None,
    }


@app.get("/outlook/status")
def outlook_status(user: int = Depends(current_user)) -> Response:
    cfg = auth.settings()
    conn = db.connect()
    try:
        body = _outlook_status(conn, cfg, user)
    finally:
        conn.close()
    return Response(json.dumps(body), media_type="application/json", headers=NO_STORE)


@app.get("/outlook/connect")
def outlook_connect(user: int = Depends(current_user)) -> RedirectResponse:
    """Send the signed-in person to Microsoft to allow read-only calendar access."""
    cfg = auth.settings()
    if "microsoft" not in cfg.keys:
        raise HTTPException(404, "Outlook is not set up.")
    try:
        address, remembered = oidc.start("microsoft", cfg.keys["microsoft"][0], f"{cfg.base_url}/auth/microsoft/callback",
                                         _http, scope=outlook.SCOPE, prompt="select_account")
    except oidc.SignInError as error:
        return _outlook_failed(error.code)
    remembered["link"] = "outlook"
    response = RedirectResponse(address, status_code=303, headers=NO_STORE)
    response.set_cookie(auth.OAUTH_COOKIE, auth.make_oauth_state(cfg, remembered), max_age=auth.OAUTH_MINUTES * 60,
                        path="/auth", **_cookie_options(cfg))
    return response


@app.post("/outlook/sync")
def outlook_sync(force: bool = False, user: int = Depends(current_user)) -> Response:
    """Refresh the Outlook meetings. Without force, nothing happens if it ran in the last five minutes."""
    cfg = auth.settings()
    conn = db.connect()
    try:
        link = db.get_outlook_link(conn, user)
        if link is None or "microsoft" not in cfg.keys:
            result = {"ok": False, "connected": False}
        elif not force and link["state"] == "ok" and not outlook.is_due(link, _now()):
            result = {"ok": True, "skipped": True}
        else:
            client_id, client_secret = cfg.keys["microsoft"]
            result = outlook.sync(conn, user, secret=cfg.secret, client_id=client_id, client_secret=client_secret,
                                  http=_http, now=_now(), tz=ROTATION.tz)
        result["status"] = _outlook_status(conn, cfg, user)
    finally:
        conn.close()
    return Response(json.dumps(result), media_type="application/json", headers=NO_STORE)


@app.delete("/outlook")
def outlook_disconnect(user: int = Depends(current_user)) -> dict:
    """Forget the connection and remove every Outlook meeting."""
    conn = db.connect()
    try:
        removed = db.delete_outlook_link(conn, user)
    finally:
        conn.close()
    return {"removed": removed}


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/rotation")
def get_rotation(user: int = Depends(current_user)) -> dict:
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
    user: int = Depends(current_user),
) -> dict:
    """What is my next shift? (Or the one I am in right now.)"""
    moment = now or _now()
    if moment.tzinfo is None:
        raise HTTPException(422, "now needs a time zone, for example 2026-12-09T00:19:00+01:00")
    conn = db.connect()
    try:
        exceptions = db.list_exceptions(conn, user)
    finally:
        conn.close()
    shift, in_progress = next_shift(ROTATION, exceptions, moment)
    return describe_next(shift, in_progress, moment.astimezone(ROTATION.tz))


@app.get("/shifts")
def get_shifts(
    start: Optional[date] = Query(None, description="First day, default today"),
    end: Optional[date] = Query(None, description="Last day, default 13 days after start"),
    user: int = Depends(current_user),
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
        exceptions = db.list_exceptions(conn, user, start=first, end=last)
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
def get_exceptions(start: Optional[date] = None, end: Optional[date] = None, user: int = Depends(current_user)) -> list:
    """Every day change you made (leave, extra shifts, swaps ...)."""
    conn = db.connect()
    try:
        return [exception_to_dict(e) for e in db.list_exceptions(conn, user, start=start, end=end)]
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
    user: int = Depends(current_user),
) -> dict:
    """Add a change to one day. kind: leave, label, cancel, extra or swap."""
    try:
        exc = exception_from_payload(payload, ROTATION)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    conn = db.connect()
    try:
        saved = db.add_exception(conn, exc, user)
    finally:
        conn.close()
    return exception_to_dict(saved)


@app.put("/exceptions/{exception_id}")
def edit_exception(exception_id: int, payload: dict = Body(...), user: int = Depends(current_user)) -> dict:
    """Change a day change you made earlier."""
    try:
        exc = exception_from_payload(payload, ROTATION)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    conn = db.connect()
    try:
        if not db.update_exception(conn, exception_id, exc, user):
            raise HTTPException(404, "no such change")
    finally:
        conn.close()
    return exception_to_dict(exc)


@app.delete("/exceptions/{exception_id}", status_code=204)
def undo_exception(exception_id: int, user: int = Depends(current_user)) -> Response:
    """Undo a day change."""
    conn = db.connect()
    try:
        removed = db.delete_exception(conn, exception_id, user)
    finally:
        conn.close()
    if not removed:
        raise HTTPException(404, "no such change")
    return Response(status_code=204)


# --- meetings and life items ---------------------------------------------------


def _refuse_synced(conn, event_id: int, user: int) -> None:
    if db.event_source(conn, event_id, user) == "outlook":
        raise HTTPException(409, "This meeting comes from Outlook. Change it there, or disconnect Outlook.")


def _timeline_with_neighbours(conn, user: int, first: date, last: date):
    """Shifts for a range plus the day before, so a night shift that began yesterday still counts."""
    before = first - timedelta(days=1)
    exceptions = db.list_exceptions(conn, user, start=before, end=last)
    return build_timeline(ROTATION, exceptions, before, last)


def _load_events(conn, user: int, first: date, last: date) -> list:
    """One-off items plus the occurrences of repeating series, in time order."""
    events = db.list_events(conn, user, start=first, end=last)
    series_list = db.list_series(conn, user, until=last)
    skips = db.list_skips(conn, [s.id for s in series_list])
    for series in series_list:
        events.extend(expand_series(series, skips[series.id], first, last, ROTATION.tz))
    events.sort(key=lambda e: (e.start.astimezone(UTC), e.key))
    return events


def _events_with_clashes(conn, user: int, first: date, last: date) -> list:
    events = _load_events(conn, user, first, last)
    shifts = _timeline_with_neighbours(conn, user, first, last).shifts
    clashes = find_clashes(events, shifts)
    return [event_to_dict(e, clashes[e.key]) for e in events]


@app.get("/events")
def get_events(
    start: Optional[date] = Query(None, description="First day, default today"),
    end: Optional[date] = Query(None, description="Last day, default same as start"),
    user: int = Depends(current_user),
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
        return _events_with_clashes(conn, user, first, last)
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
    user: int = Depends(current_user),
) -> dict:
    """Add a meeting or a life item. Add "repeat" (every_weeks plus either until or count) for a repeating one."""
    try:
        event = event_from_payload(payload, ROTATION)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    conn = db.connect()
    try:
        if event.repeat is not None:
            series = db.add_series(conn, series_from_event(event), user)
            key = f"s{series.id}:{event.day.isoformat()}"
        else:
            saved = db.add_event(conn, event, user)
            key = saved.key
        day_items = _events_with_clashes(conn, user, event.day, event.day)
    finally:
        conn.close()
    return next(item for item in day_items if item["key"] == key)


@app.put("/events/{event_id}")
def edit_event(event_id: int, payload: dict = Body(...), user: int = Depends(current_user)) -> dict:
    """Change a one-off meeting or life item."""
    try:
        event = event_from_payload({**payload, "repeat": None}, ROTATION)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    conn = db.connect()
    try:
        _refuse_synced(conn, event_id, user)
        if not db.update_event(conn, event_id, event, user):
            raise HTTPException(404, "no such item")
        day_items = _events_with_clashes(conn, user, event.day, event.day)
    finally:
        conn.close()
    return next(item for item in day_items if item["key"] == f"e{event_id}")


@app.delete("/events/{event_id}", status_code=204)
def delete_event(event_id: int, user: int = Depends(current_user)) -> Response:
    """Remove a one-off meeting or life item."""
    conn = db.connect()
    try:
        _refuse_synced(conn, event_id, user)
        removed = db.delete_event(conn, event_id, user)
    finally:
        conn.close()
    if not removed:
        raise HTTPException(404, "no such item")
    return Response(status_code=204)


# --- repeating series ----------------------------------------------------------


@app.put("/series/{series_id}")
def edit_series(series_id: int, payload: dict = Body(...), user: int = Depends(current_user)) -> dict:
    """Change every occurrence of a repeating meeting (title, times, office, optional, how long it repeats)."""
    conn = db.connect()
    try:
        current = db.get_series(conn, series_id, user)
        if current is None:
            raise HTTPException(404, "no such repeating meeting")
        try:
            series = series_from_payload(payload, current.start_day)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        db.update_series(conn, series_id, series, user)
    finally:
        conn.close()
    return {"series_id": series_id, "updated": True}


@app.delete("/series/{series_id}", status_code=204)
def delete_series(series_id: int, user: int = Depends(current_user)) -> Response:
    """Remove a repeating meeting, every occurrence."""
    conn = db.connect()
    try:
        removed = db.delete_series(conn, series_id, user)
    finally:
        conn.close()
    if not removed:
        raise HTTPException(404, "no such repeating meeting")
    return Response(status_code=204)


@app.post("/series/{series_id}/skips", status_code=201)
def skip_occurrence(series_id: int, payload: dict = Body(..., examples=[{"day": "2026-12-22"}]), user: int = Depends(current_user)) -> dict:
    """Remove just one occurrence of a repeating meeting."""
    try:
        day = parse_day(payload.get("day"))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    conn = db.connect()
    try:
        if not db.add_skip(conn, series_id, day, user):
            raise HTTPException(404, "no such repeating meeting")
    finally:
        conn.close()
    return {"series_id": series_id, "day": day.isoformat()}


@app.delete("/series/{series_id}/skips/{day}", status_code=204)
def restore_occurrence(series_id: int, day: date, user: int = Depends(current_user)) -> Response:
    """Bring back one occurrence that was removed (this is the Undo of a single removal)."""
    conn = db.connect()
    try:
        removed = db.remove_skip(conn, series_id, day, user)
    finally:
        conn.close()
    if not removed:
        raise HTTPException(404, "that occurrence was not removed")
    return Response(status_code=204)


# --- your data: export and delete ----------------------------------------------


@app.get("/export.json")
def export_json(user: int = Depends(current_user)) -> Response:
    """Everything you entered, as one JSON file."""
    conn = db.connect()
    try:
        exceptions = db.list_exceptions(conn, user)
        events = db.list_events(conn, user)
        series_list = db.list_series(conn, user)
        skips = db.list_skips(conn, [s.id for s in series_list])
    finally:
        conn.close()
    body = {
        "exported_at": _now().isoformat(),
        "rotation": get_rotation(user),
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
    user: int = Depends(current_user),
) -> Response:
    """Shifts, day changes, meetings (repeats included) and life items for a range, as a CSV file."""
    first = start or _now().date()
    last = end or first + timedelta(days=364)
    if last < first or (last - first).days > MAX_RANGE_DAYS:
        raise HTTPException(422, f"choose a range of at most {MAX_RANGE_DAYS} days")
    conn = db.connect()
    try:
        exceptions = db.list_exceptions(conn, user, start=first, end=last)
        events = _load_events(conn, user, first, last)
    finally:
        conn.close()
    timeline = build_timeline(ROTATION, exceptions, first, last)
    return Response(
        to_csv(timeline.shifts, timeline.markers, events),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="orbitly-calendar.csv"'},
    )


@app.delete("/data")
def delete_my_data(user: int = Depends(current_user)) -> dict:
    """Delete everything you entered (day changes, meetings, repeats, life items). Your rotation stays."""
    conn = db.connect()
    try:
        return db.delete_all_user_data(conn, user)
    finally:
        conn.close()


# The web app (the screens). Mounted last so the API routes above win.
WEB_DIR = Path(__file__).resolve().parents[2] / "web"
if WEB_DIR.is_dir():
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
