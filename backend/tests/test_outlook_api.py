"""Web-layer checks for the Outlook connection. Skipped automatically when FastAPI is not installed."""

import urllib.parse
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from test_outlook import FakeMicrosoft, item  # noqa: E402
from test_signin import CLIENT_ID, KEY_JWK, token  # noqa: E402


def _setup(tmp_path, monkeypatch, microsoft=False):
    monkeypatch.setattr("orbitly.db.DB_PATH", str(tmp_path / "ol.db"))
    monkeypatch.setenv("ORBITLY_SECRET", "t" * 40)
    for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET", "ORBITLY_DEV_LOGIN"):
        monkeypatch.delenv(name, raising=False)
    if microsoft:
        monkeypatch.setenv("MICROSOFT_CLIENT_ID", CLIENT_ID)
        monkeypatch.setenv("MICROSOFT_CLIENT_SECRET", "shh")
    from orbitly import auth, db
    from orbitly.main import app

    conn = db.connect()
    user = db.create_user(conn, "google", "tester")
    conn.close()
    visitor = TestClient(app)
    visitor.cookies.set(auth.SESSION_COOKIE, auth.make_session(auth.settings(), user))
    return visitor, user


class FakeWorld(FakeMicrosoft):
    """Microsoft for the whole round trip: sign-in token, keys, refresh and calendar."""

    def __init__(self):
        super().__init__(pages=[{"value": [item("2026-12-15T14:00:00", "2026-12-15T15:00:00")]}] * 5)
        self.id_token = None

    def get_json(self, url, headers=None):
        if url == "https://fake.example/keys":
            return {"keys": [KEY_JWK]}
        return super().get_json(url, headers)

    def post_form(self, url, data):
        self.posted.append((url, data))
        if data["grant_type"] == "authorization_code":
            return {"id_token": self.id_token, "access_token": "acc", "refresh_token": "ref"}
        return {"access_token": "acc2", "refresh_token": "ref2"}

    def calendar_calls(self):
        return [call for call in self.requested if call[0].startswith("https://graph.microsoft.com/")]


def test_outlook_needs_a_signed_in_visitor(tmp_path, monkeypatch):
    visitor, _ = _setup(tmp_path, monkeypatch)
    from orbitly.main import app

    stranger = TestClient(app)
    assert stranger.get("/outlook/status").status_code == 401
    assert stranger.post("/outlook/sync").status_code == 401
    assert stranger.delete("/outlook").status_code == 401


def test_without_microsoft_keys_outlook_is_not_offered(tmp_path, monkeypatch):
    visitor, _ = _setup(tmp_path, monkeypatch)
    assert visitor.get("/outlook/status").json() == {"available": False, "connected": False, "needs_reconnect": False, "last_sync": None}
    assert visitor.get("/outlook/connect", follow_redirects=False).status_code == 404


def test_connecting_outlook_end_to_end_with_a_fake_microsoft(tmp_path, monkeypatch):
    visitor, user = _setup(tmp_path, monkeypatch, microsoft=True)
    from orbitly import db, main

    world = FakeWorld()
    monkeypatch.setattr(main, "_http", world)
    monkeypatch.setattr(main, "_now", lambda: datetime(2026, 12, 14, 19, 0, tzinfo=ZoneInfo("Europe/Amsterdam")))

    start = visitor.get("/outlook/connect", follow_redirects=False)
    assert start.status_code == 303
    query = urllib.parse.parse_qs(urllib.parse.urlparse(start.headers["location"]).query)
    assert "Calendars.Read" in query["scope"][0]
    world.id_token = token("microsoft", nonce=query["nonce"][0])

    back = visitor.get("/auth/microsoft/callback", params={"code": "c", "state": query["state"][0]}, follow_redirects=False)
    assert back.status_code == 303 and back.headers["location"] == "/?outlook=connected"

    conn = db.connect()
    try:
        assert db.get_outlook_link(conn, user)["state"] == "ok"
        assert [e.source for e in db.list_events(conn, user)] == ["outlook"]
        # Microsoft did NOT become a second account
        assert db.find_user(conn, "microsoft", "1234567890") is None
    finally:
        conn.close()

    status = visitor.get("/outlook/status").json()
    assert status["connected"] is True and status["needs_reconnect"] is False

    calls = len(world.calendar_calls())
    assert visitor.post("/outlook/sync").json()["skipped"] is True  # ran a moment ago
    assert len(world.calendar_calls()) == calls
    assert visitor.post("/outlook/sync", params={"force": "true"}).json()["ok"] is True

    assert visitor.delete("/outlook").json() == {"removed": 1}
    assert visitor.get("/outlook/status").json()["connected"] is False


def test_the_connect_link_only_works_for_the_person_who_started_it(tmp_path, monkeypatch):
    visitor, _ = _setup(tmp_path, monkeypatch, microsoft=True)
    from orbitly import main
    from orbitly.main import app

    world = FakeWorld()
    monkeypatch.setattr(main, "_http", world)
    start = visitor.get("/outlook/connect", follow_redirects=False)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(start.headers["location"]).query)
    world.id_token = token("microsoft", nonce=query["nonce"][0])
    signed_out = TestClient(app)
    signed_out.cookies.set("orbitly_oauth", visitor.cookies.get("orbitly_oauth"))
    back = signed_out.get("/auth/microsoft/callback", params={"code": "c", "state": query["state"][0]}, follow_redirects=False)
    assert back.headers["location"] == "/?outlook_error=expired"


def test_outlook_meetings_cannot_be_edited_or_removed_here(tmp_path, monkeypatch):
    visitor, user = _setup(tmp_path, monkeypatch, microsoft=True)
    from orbitly import db, outlook

    tz = ZoneInfo("Europe/Amsterdam")
    conn = db.connect()
    try:
        db.replace_outlook_events(conn, user, outlook.to_events([item("2026-12-15T14:00:00", "2026-12-15T15:00:00")], tz),
                                  date(2026, 12, 14), date(2026, 12, 20))
        event_id = db.list_events(conn, user)[0].id
    finally:
        conn.close()
    payload = {"kind": "meeting", "day": "2026-12-15", "title": "x", "start": "09:00", "end": "10:00"}
    assert visitor.put(f"/events/{event_id}", json=payload).status_code == 409
    assert visitor.delete(f"/events/{event_id}").status_code == 409
    events = visitor.get("/events", params={"start": "2026-12-15", "end": "2026-12-15"}).json()
    assert events[0]["source"] == "outlook" and events[0]["title"] == "Outlook meeting"
