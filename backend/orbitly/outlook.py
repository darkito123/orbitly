"""Outlook calendar: bring the TIMES of your meetings in, nothing else.

How it works, in order:
1. "Connect Outlook" sends the signed-in user to Microsoft to allow read-only calendar access
   (permission "Calendars.Read"). Orbitly is NOT signing in with Microsoft here: it is the same
   account as before, with a calendar connected to it.
2. Microsoft returns a code. We swap it for a refresh token (a long-lived key that lets Orbitly
   ask for fresh access later without you). It is locked with `secretbox` before it is saved.
3. To sync we trade that key for a short access token, ask Microsoft Graph for the calendar view
   of the coming weeks, and request ONLY start, end, all-day, cancelled and busy/free. Titles,
   attendees, places and notes are never requested, so they cannot be stored.
4. The meetings become "Outlook meeting" items (source "outlook"). A sync replaces the Outlook
   items in the window; your own meetings are never touched. They are read-only in Orbitly.

Disconnect deletes the key and every Outlook item.
"""

from __future__ import annotations

import urllib.parse
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from . import db, oidc, secretbox
from .events import Event

SCOPE = "openid offline_access Calendars.Read"
GRAPH_VIEW = "https://graph.microsoft.com/v1.0/me/calendarView"
TITLE = "Outlook meeting"
DAYS_BEFORE = 1
DAYS_AHEAD = 60
MIN_SECONDS_BETWEEN_SYNCS = 300
MAX_PAGES = 10
UTC = timezone.utc


def _parse_graph_time(value: str) -> datetime:
    """Graph answers like 2026-12-15T14:00:00.0000000 (we ask for UTC)."""
    return datetime.fromisoformat(value.split(".")[0]).replace(tzinfo=UTC)


def to_events(items: list, tz: ZoneInfo) -> list:
    """Meetings that should show in Orbitly: not all-day, not cancelled, not marked free."""
    events = []
    for item in items:
        if not isinstance(item, dict) or item.get("isAllDay") or item.get("isCancelled"):
            continue
        if item.get("showAs") == "free":
            continue
        try:
            start = _parse_graph_time(item["start"]["dateTime"]).astimezone(tz)
            end = _parse_graph_time(item["end"]["dateTime"]).astimezone(tz)
        except (KeyError, TypeError, ValueError):
            continue
        day = start.date()
        if end.date() != day:  # items cannot cross midnight yet: keep the part inside the first day
            end = datetime.combine(day, time(23, 59), tzinfo=tz)
        if end <= start:
            continue
        events.append(Event(day=day, kind="meeting", title=TITLE, start=start, end=end, source="outlook"))
    return events


def window(now: datetime, tz: ZoneInfo) -> tuple:
    today = now.astimezone(tz).date()
    return today - timedelta(days=DAYS_BEFORE), today + timedelta(days=DAYS_AHEAD)


def _view_address(first: date, last: date, tz: ZoneInfo) -> str:
    start = datetime.combine(first, time(0, 0), tzinfo=tz).astimezone(UTC)
    end = datetime.combine(last + timedelta(days=1), time(0, 0), tzinfo=tz).astimezone(UTC)
    query = urllib.parse.urlencode({
        "startDateTime": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "endDateTime": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "$select": "start,end,isAllDay,isCancelled,showAs",
        "$top": "100",
    })
    return f"{GRAPH_VIEW}?{query}"


def fetch_items(access_token: str, first: date, last: date, tz: ZoneInfo, http) -> list:
    headers = {"Authorization": f"Bearer {access_token}", "Prefer": 'outlook.timezone="UTC"', "Accept": "application/json"}
    address, items = _view_address(first, last, tz), []
    for _ in range(MAX_PAGES):
        page = http.get_json(address, headers=headers)
        items.extend(page.get("value", []) if isinstance(page, dict) else [])
        address = page.get("@odata.nextLink") if isinstance(page, dict) else None
        if not address:
            break
        if not address.startswith("https://graph.microsoft.com/"):  # never follow a link elsewhere
            raise oidc.SignInError("provider_refused", "Outlook gave an unexpected answer.")
    return items


def refresh_access(client_id: str, client_secret: str, refresh_token: str, http) -> dict:
    """Trade the saved key for a short access token. Raises SignInError."""
    doc = oidc.discovery("microsoft", http)
    answer = http.post_form(doc["token_endpoint"], {
        "grant_type": "refresh_token", "refresh_token": refresh_token,
        "client_id": client_id, "client_secret": client_secret, "scope": SCOPE,
    })
    if not isinstance(answer, dict) or not isinstance(answer.get("access_token"), str):
        raise oidc.SignInError("bad_token", "Outlook could not be reached with the saved connection.")
    return answer


def connect(conn, user: int, secret: str, tokens: dict) -> None:
    """Save the connection from a finished Microsoft sign-in (`tokens` from oidc.finish)."""
    refresh = tokens.get("refresh_token")
    if not isinstance(refresh, str) or not refresh:
        raise oidc.SignInError("no_calendar", "Microsoft did not allow calendar access.")
    db.save_outlook_link(conn, user, secretbox.lock(secret, refresh))


def is_due(link: Optional[dict], now: datetime) -> bool:
    if not link or not link.get("last_sync"):
        return True
    try:
        last = datetime.fromisoformat(link["last_sync"])
    except ValueError:
        return True
    return (now - last).total_seconds() >= MIN_SECONDS_BETWEEN_SYNCS


def sync(conn, user: int, *, secret: str, client_id: str, client_secret: str, http, now: datetime, tz: ZoneInfo) -> dict:
    """Refresh the Outlook items for this user. Returns {"ok", "count"} or {"ok": False, "needs_reconnect"/"temporary"}."""
    link = db.get_outlook_link(conn, user)
    if not link:
        return {"ok": False, "connected": False}
    refresh = secretbox.unlock(secret, link["refresh_token"])
    if refresh is None:
        db.update_outlook_link(conn, user, state="reconnect")
        return {"ok": False, "needs_reconnect": True}
    try:
        tokens = refresh_access(client_id, client_secret, refresh, http)
        first, last = window(now, tz)
        items = fetch_items(tokens["access_token"], first, last, tz, http)
    except oidc.SignInError as error:
        if error.code == "provider_unreachable":
            return {"ok": False, "temporary": True}
        db.update_outlook_link(conn, user, state="reconnect")
        return {"ok": False, "needs_reconnect": True}
    events = to_events(items, tz)
    db.replace_outlook_events(conn, user, events, first, last)
    new_refresh = tokens.get("refresh_token")
    db.update_outlook_link(
        conn, user, state="ok", last_sync=now.isoformat(),
        refresh_token=secretbox.lock(secret, new_refresh) if isinstance(new_refresh, str) and new_refresh else None,
    )
    return {"ok": True, "count": len(events)}
