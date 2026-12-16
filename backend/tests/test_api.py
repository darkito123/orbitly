"""Tests of the web layer. They are skipped automatically when FastAPI is not installed."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402


def _app(tmp_path, monkeypatch):
    monkeypatch.setattr("orbitly.db.DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setenv("ORBITLY_SECRET", "t" * 40)
    for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET", "ORBITLY_DEV_LOGIN"):
        monkeypatch.delenv(name, raising=False)
    from orbitly.main import app

    return app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """A signed-in visitor."""
    from orbitly import auth, db

    app = _app(tmp_path, monkeypatch)
    conn = db.connect()
    user = db.create_user(conn, "google", "tester")
    conn.close()
    visitor = TestClient(app)
    visitor.cookies.set(auth.SESSION_COOKIE, auth.make_session(auth.settings(), user))
    return visitor


@pytest.fixture()
def anonymous(tmp_path, monkeypatch):
    """Someone who has not signed in."""
    return TestClient(_app(tmp_path, monkeypatch))


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_web_app_is_served_next_to_the_api(client):
    page = client.get("/")
    assert page.status_code == 200 and "Orbitly" in page.text
    assert client.get("/manifest.webmanifest").status_code == 200
    assert client.get("/app.js").status_code == 200
    assert client.get("/rotation").json()["timezone"] == "Europe/Amsterdam"  # API still wins


def test_next_during_the_night_shift(client):
    reply = client.get("/next", params={"now": "2026-12-09T00:19:00+01:00"}).json()
    assert reply["in_progress"] is True
    assert reply["shift"]["kind"] == "night"


def test_next_without_a_time_zone_is_rejected(client):
    assert client.get("/next", params={"now": "2026-12-09T00:19:00"}).status_code == 422


def test_shifts_range(client):
    reply = client.get("/shifts", params={"start": "2026-12-14", "end": "2026-12-18"}).json()
    assert len(reply["shifts"]) == 5
    assert {s["kind"] for s in reply["shifts"]} == {"normal"}


def test_leave_then_undo(client):
    created = client.post("/exceptions", json={"day": "2026-12-14", "kind": "leave", "reason": "vacation"})
    assert created.status_code == 201
    exc_id = created.json()["id"]
    reply = client.get("/shifts", params={"start": "2026-12-14", "end": "2026-12-14"}).json()
    assert reply["shifts"] == [] and reply["markers"][0]["reason"] == "vacation"
    assert client.delete(f"/exceptions/{exc_id}").status_code == 204
    reply = client.get("/shifts", params={"start": "2026-12-14", "end": "2026-12-14"}).json()
    assert len(reply["shifts"]) == 1
    assert client.delete(f"/exceptions/{exc_id}").status_code == 404


def test_bad_exception_gets_a_plain_message(client):
    reply = client.post("/exceptions", json={"day": "2026-12-14", "kind": "leave"})
    assert reply.status_code == 422
    assert "reason" in reply.json()["detail"]


def test_repeating_meeting_through_the_api(client):
    body = {"kind": "meeting", "day": "2026-12-15", "title": "Shop floor", "start": "15:00", "end": "15:15",
            "needs_office": True, "repeat": {"every_weeks": 1, "until": "2027-03-31"}}
    created = client.post("/events", json=body)
    assert created.status_code == 201 and created.json()["series_id"] is not None
    series_id = created.json()["series_id"]

    found = client.get("/events", params={"start": "2026-12-14", "end": "2027-04-05"}).json()
    assert len(found) == 16 and all(e["needs_office"] for e in found)

    assert client.post(f"/series/{series_id}/skips", json={"day": "2026-12-22"}).status_code == 201
    assert len(client.get("/events", params={"start": "2026-12-14", "end": "2027-04-05"}).json()) == 15
    assert client.delete(f"/series/{series_id}/skips/2026-12-22").status_code == 204

    changed = dict(body, title="Shop floor daily", start="15:30", end="15:45")
    assert client.put(f"/series/{series_id}", json=changed).status_code == 200
    first = client.get("/events", params={"start": "2026-12-15"}).json()[0]
    assert first["title"] == "Shop floor daily" and first["start"].startswith("2026-12-15T15:30")

    assert client.delete(f"/series/{series_id}").status_code == 204
    assert client.get("/events", params={"start": "2026-12-14", "end": "2027-04-05"}).json() == []


def test_bad_repeat_and_editing_one_off_items(client):
    bad = {"kind": "meeting", "day": "2026-12-15", "start": "15:00", "end": "15:15", "repeat": {"every_weeks": 1}}
    assert client.post("/events", json=bad).status_code == 422

    one = {"kind": "life", "day": "2026-12-16", "title": "Delivery", "start": "13:00", "end": "17:00"}
    saved = client.post("/events", json=one).json()
    moved = client.put(f"/events/{saved['id']}", json=dict(one, day="2026-12-17", title="Delivery moved"))
    assert moved.status_code == 200 and moved.json()["day"] == "2026-12-17"
    assert client.put("/events/999", json=one).status_code == 404

    change = client.post("/exceptions", json={"day": "2026-12-16", "kind": "leave", "reason": "vacation"}).json()
    edited = client.put(f"/exceptions/{change['id']}", json={"day": "2026-12-16", "kind": "leave", "reason": "sick"})
    assert edited.status_code == 200 and edited.json()["reason"] == "sick"


def test_nothing_personal_is_shown_without_signing_in(anonymous):
    for path in ("/rotation", "/next", "/shifts", "/exceptions", "/events", "/export.json", "/export.csv"):
        assert anonymous.get(path).status_code == 401, path
    assert anonymous.post("/events", json={}).status_code == 401
    assert anonymous.delete("/data").status_code == 401
    assert anonymous.delete("/auth/account").status_code == 401


def test_public_parts_stay_public(anonymous):
    assert anonymous.get("/health").status_code == 200
    assert anonymous.get("/").status_code == 200
    me = anonymous.get("/auth/me").json()
    assert me == {"signed_in": False, "providers": [], "dev": False, "demo": False}


def test_a_forged_session_cookie_is_refused(anonymous):
    anonymous.cookies.set("orbitly_session", "not-a-real-cookie")
    assert anonymous.get("/next").status_code == 401


def test_dev_login_is_off_by_default(anonymous):
    assert anonymous.get("/auth/dev/login", follow_redirects=False).status_code == 404


def test_sign_out_and_delete_account(client):
    assert client.get("/auth/me").json()["signed_in"] is True
    client.post("/exceptions", json={"day": "2026-12-16", "kind": "label", "label": "x"})
    assert client.delete("/auth/account").json()["day_changes"] == 1
    client.cookies.clear()
    assert client.get("/auth/me").json()["signed_in"] is False
